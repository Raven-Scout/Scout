"""The long-lived Claude token scheduled runs use instead of the interactive login (#267, run-health P6).

An interactive ``claude`` login expires, and every scheduled run then dies on startup.
``claude setup-token`` mints a token that lasts a year; ``scoutctl auth setup-token``
stores it here, and ``scout/scripts/claude-with-retry.sh`` exports it as
``CLAUDE_CODE_OAUTH_TOKEN`` for every run when the variable is not already set.

Storage sits behind ``TokenStore``. On macOS the token is a generic-password item in
the login Keychain (service ``scout-claude-oauth-token``, account = the user). Elsewhere
it is one 0600 file at ``~/.config/scout/claude-oauth-token``. Both live outside the
vault and are never committed (run-health spec §6, Q6 as amended 2026-10-12). A
``~/.config/scout/claude-oauth-token.meta.json`` records when the token was stored,
never the token, so doctor and ``scoutctl health`` can warn before the year runs out:
the CLI offers no way to ask a token's expiry.

The token never goes into an argv: the Keychain item is written through
``security -i``, which reads its command from stdin, and read back with
``find-generic-password -w``.

Nothing here prints, logs or returns the token except ``TokenStore.read``.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import platform
import pwd
import re
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import FrameType
from typing import Any, Protocol, runtime_checkable

from scout.plural import count

TOKEN_FILENAME = "claude-oauth-token"
META_FILENAME = "claude-oauth-token.meta.json"
ENV_VAR = "CLAUDE_CODE_OAUTH_TOKEN"
# `claude setup-token` says its token is valid for one year.
TOKEN_LIFETIME = timedelta(days=365)
# Inside this window doctor and run health warn (yellow) that the token is about to lapse.
EXPIRY_WARNING = timedelta(days=30)
SETUP_COMMAND = "scoutctl auth setup-token"
# Claude Code loads claude.ai connectors only for a subscription login, never for a token from
# `claude setup-token` (Claude Code docs). Said before every switch to a token, until scheduled
# runs can keep them another way; `scout.claude_ai_offer` measures it on each run.
CONNECTORS_WARNING = (
    "Heads up: scheduled runs that sign in with a long-lived token get none of your claude.ai "
    "connectors (Granola, Slack, Gmail…). Claude Code loads those only for your interactive Claude "
    "login. MCP servers you added yourself (claude mcp add) still work."
)
CONNECTORS_NOTE = (
    "Runs that use this token get none of your claude.ai connectors; to get them back: scoutctl auth clear"
)
# `scoutctl auth status --json` and the `status` inside `auth sign-in` / `verify` / `clear --json` (#894).
STATUS_SCHEMA_VERSION = 1
KEYCHAIN_SERVICE = "scout-claude-oauth-token"
# `security` exits 44 (errSecItemNotFound) when there is no such item.
_SECURITY_NOT_FOUND = 44

_MIN_TOKEN_LEN = 20
# What `claude setup-token` prints (sk-ant-oat01-…), with room for base64-ish variants. No
# whitespace or shell/`security -i` metacharacters, so a token can be put on a command line.
_TOKEN_CHARS = re.compile(r"[A-Za-z0-9._~+/=-]+")
_ACCOUNT_CHARS = re.compile(r"[A-Za-z0-9._-]+")
_EXPORT_PREFIX = re.compile(rf"^(?:export\s+)?{ENV_VAR}=")


def config_dir(home: Path | None = None) -> Path:
    return (home if home is not None else Path.home()) / ".config" / "scout"


@runtime_checkable
class TokenStore(Protocol):
    """Where the token lives. ``kind`` and ``location`` are safe to print."""

    kind: str
    location: str
    meta_path: Path

    def exists(self) -> bool: ...

    def read(self) -> str | None: ...

    def write(self, token: str) -> None: ...

    def delete(self) -> bool: ...

    def permission_problem(self) -> str | None: ...


class FileTokenStore:
    """The token on one line of a 0600 file in a 0700 directory."""

    kind = "file"

    def __init__(self, path: Path) -> None:
        self.path = path
        self.location = str(path)
        self.meta_path = path.parent / META_FILENAME

    def exists(self) -> bool:
        return self.path.is_file()

    def read(self) -> str | None:
        """The stored token, or None when there is none. Raises OSError when it can't be read."""
        if not self.path.is_file():
            return None
        token = self.path.read_text(encoding="utf-8").strip()
        return token or None

    def write(self, token: str) -> None:
        _write_private(self.path, token + "\n")

    def delete(self) -> bool:
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True

    def permission_problem(self) -> str | None:
        try:
            mode = stat.S_IMODE(self.path.stat().st_mode)
        except OSError:
            return None
        if mode & 0o077:
            return (
                f"{self.path} is readable by other users (mode {mode:04o}); "
                f"it holds your Claude token. Fix: chmod 600 {self.path}"
            )
        return None


class KeychainTokenStore:
    """The token as a generic-password item in the macOS login Keychain, through ``security``.

    ``security`` is found on PATH (tests put a fake one first). A locked Keychain or a
    refused read raises OSError; ``status`` reports it and the runner falls back to the login.
    """

    kind = "keychain"

    def __init__(self, meta_dir: Path, *, account: str | None = None, security: str = "security") -> None:
        self.account = account or pwd.getpwuid(os.getuid()).pw_name
        self.security = security
        self.location = f"the macOS Keychain (item {KEYCHAIN_SERVICE})"
        self.meta_path = meta_dir / META_FILENAME

    def _run(self, args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        # Output is captured and never shown: `find-generic-password -w` prints the token.
        try:
            return subprocess.run(
                [self.security, *args], input=stdin, capture_output=True, text=True, timeout=30, check=False
            )
        except (OSError, subprocess.SubprocessError) as e:
            raise OSError(f"couldn't run {self.security}: {e}") from None

    def _item(self) -> list[str]:
        return ["-s", KEYCHAIN_SERVICE, "-a", self.account]

    def _refused(self, what: str, code: int) -> OSError:
        return OSError(f"the Keychain refused to {what} (security exit {code}); it may be locked")

    def exists(self) -> bool:
        rc = self._run(["find-generic-password", *self._item()]).returncode
        if rc in (0, _SECURITY_NOT_FOUND):
            return rc == 0
        raise self._refused("look up the token", rc)

    def read(self) -> str | None:
        proc = self._run(["find-generic-password", *self._item(), "-w"])
        if proc.returncode == _SECURITY_NOT_FOUND:
            return None
        if proc.returncode != 0:
            raise self._refused("read the token", proc.returncode)
        return proc.stdout.strip() or None

    def write(self, token: str) -> None:
        if not _ACCOUNT_CHARS.fullmatch(self.account) or not _TOKEN_CHARS.fullmatch(token):
            raise OSError("can't store this token or account name in the Keychain")
        # Through stdin (`security -i` reads commands there), never argv, which `ps` shows.
        line = f"add-generic-password -U -s {KEYCHAIN_SERVICE} -a {self.account} -w {token}\n"
        self._run(["-i"], stdin=line)
        # `security -i` can exit 0 after a failed command, so read it back to know.
        if self.read() != token:
            raise OSError("the Keychain didn't keep the token")

    def delete(self) -> bool:
        rc = self._run(["delete-generic-password", *self._item()]).returncode
        if rc in (0, _SECURITY_NOT_FOUND):
            return rc == 0
        raise self._refused("remove the token", rc)

    def permission_problem(self) -> str | None:
        return None  # the Keychain's own access control applies


def _system() -> str:
    return platform.system()


def default_store(home: Path | None = None) -> TokenStore:
    """The Keychain on macOS, the 0600 file elsewhere. Keep in step with claude-with-retry.sh."""
    if _system() == "Darwin":
        return KeychainTokenStore(config_dir(home))
    return FileTokenStore(config_dir(home) / TOKEN_FILENAME)


def meta_path(store: TokenStore) -> Path:
    return store.meta_path


def _write_private(path: Path, text: str) -> None:
    """Atomically write ``text`` to ``path`` as 0600, creating a 0700 parent."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def normalize_token(pasted: str) -> str:
    """The token in what the user pasted: bare, or an ``export CLAUDE_CODE_OAUTH_TOKEN=…`` line.

    Raises ValueError, without echoing the input, when it doesn't look like a token.
    """
    text = _EXPORT_PREFIX.sub("", pasted.strip()).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    if not text:
        raise ValueError("no token given")
    if len(text) < _MIN_TOKEN_LEN or not _TOKEN_CHARS.fullmatch(text):
        raise ValueError("that doesn't look like a token from `claude setup-token` (one line, no spaces)")
    return text


def iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def save_token(store: TokenStore, token: str, *, now: datetime | None = None) -> None:
    """Store ``token`` and record when it was made (the record never holds the token)."""
    store.write(token)
    meta = {"created_at": iso_z(now or datetime.now(UTC)), "source": "claude setup-token", "store": store.kind}
    _write_private(store.meta_path, json.dumps(meta, indent=2) + "\n")


def clear_token(store: TokenStore) -> bool:
    """Remove the token and its record. True when there was a token to remove."""
    removed = store.delete()
    with contextlib.suppress(FileNotFoundError):
        store.meta_path.unlink()
    return removed


def _read_created_at(path: Path) -> datetime | None:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
        raw = meta["created_at"]
        created = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return created if created.tzinfo else created.replace(tzinfo=UTC)


def parse_utc(raw: object) -> datetime | None:
    """An ISO 8601 time with a zone (``…Z`` or an offset) as UTC; None for anything else, a time without a zone too."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


# --- the interactive Claude login ("Sign in to Claude again") -------------------------

LOGIN_METHOD_UNKNOWN = "unknown"


@dataclass(frozen=True)
class LoginState:
    """The interactive Claude login as ``claude auth status --json`` described it (scout.claude_login).

    ``method`` is the CLI's ``authMethod`` (``claude.ai``, ``oauth_token``, ``api_key``, ``none`` …) or ``unknown``
    when the CLI couldn't be read, with ``problem`` saying why. ``org_id`` is only for comparing accounts inside the
    engine: no document carries it.
    """

    checked_at: datetime
    method: str
    logged_in: bool
    ends_at: datetime | None
    email: str | None
    problem: str | None
    org_id: str | None = field(default=None, repr=False)

    @property
    def known(self) -> bool:
        return self.method != LOGIN_METHOD_UNKNOWN

    def days_left(self, now: datetime) -> int | None:
        """Whole days until the login ends (negative once it has), or None when the end is unknown."""
        return (self.ends_at - now).days if self.ends_at else None

    def to_dict(self, now: datetime | None = None) -> dict:
        """The ``login`` block of ``auth status --json``; ``days_left`` counted from ``now``, else from the read."""
        return {
            "method": self.method,
            "logged_in": self.logged_in,
            "ends_at": iso_z(self.ends_at) if self.ends_at else None,
            "days_left": self.days_left(now or self.checked_at),
            "checked_at": iso_z(self.checked_at),
            "email": self.email,
            "problem": self.problem,
        }


# ~/.local/state/scout/<LOGIN_STATE_NAME>, an owner store (hook_paths.CLAUDE_LOGIN_NAME): health's warning before
# the login lapses reads it, so no run may write it. Holds no email, no organization, nothing secret.
LOGIN_STATE_NAME = "scout-claude-login.json"
LOGIN_RECORD_SCHEMA_VERSION = 1
LOGIN_RECORD_SOURCES = ("auth-status", "auth-login", "prepare-run")


@dataclass(frozen=True)
class LoginRecord:
    schema_version: int
    checked_at: datetime
    method: str
    ends_at: datetime | None
    source: str


def login_state_path(home: Path | None = None) -> Path:
    """The record's path under ``home``, else under the account's home (never ``$HOME``: a run sets its own)."""
    if home is None:
        from scout.kb import hook_paths

        home = hook_paths.account_home()
    return home / ".local" / "state" / "scout" / LOGIN_STATE_NAME


def _not_the_owner() -> str | None:
    """Why this process isn't shown to be the owner's, or None. A check that fails is not the owner."""
    from scout import paths
    from scout.sandbox import broker

    try:
        return broker.scheduled_caller(broker.owner_env(os.environ), paths.data_dir())
    except Exception as e:  # noqa: BLE001 - can't tell is not the owner
        return f"the owner check failed ({type(e).__name__})"


def record_login_state(
    state: LoginState, *, source: str, home: Path | None = None, owner_checked: bool = False
) -> bool:
    """Write ``state`` to the record (atomic, 0600). An unknown state is never written; False when nothing was
    (unknown, a caller that isn't the owner, or the store can't be written: a run's sandbox, an account with no
    home). ValueError on an unknown ``source``.

    Only the owner writes it (``broker.scheduled_caller``, as ``auth_cache.record`` asks): a scheduled run reads
    its own login, not the owner's, and a fake ``claude`` must not be able to push the end date out.
    ``owner_checked``: the caller has just shown it is the owner, so the check (a ``ps``) isn't run twice."""
    if source not in LOGIN_RECORD_SOURCES:
        raise ValueError(f"unknown login record source: {source!r}")
    if not state.known or (not owner_checked and _not_the_owner()):
        return False
    from scout import safe_write

    path = login_state_path(home)
    doc = {
        "schema_version": LOGIN_RECORD_SCHEMA_VERSION,
        "checked_at": iso_z(state.checked_at),
        "method": state.method,
        "ends_at": iso_z(state.ends_at) if state.ends_at else None,
        "source": source,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        safe_write.atomic_write_text(path, json.dumps(doc, indent=2) + "\n", mode=0o600)
    except OSError:
        return False
    return True


def read_login_record(home: Path | None = None) -> LoginRecord | None:
    """The record, or None when it is missing or malformed."""
    try:
        raw = json.loads(login_state_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    version, method, source = raw.get("schema_version"), raw.get("method"), raw.get("source")
    checked = parse_utc(raw.get("checked_at"))
    ends_raw = raw.get("ends_at")
    ends = parse_utc(ends_raw)
    if (
        type(version) is not int
        or version != LOGIN_RECORD_SCHEMA_VERSION
        or not isinstance(method, str)
        or not method
        or source not in LOGIN_RECORD_SOURCES
        or checked is None
        or (ends_raw is not None and ends is None)
    ):
        return None
    return LoginRecord(version, checked, method, ends, source)


@dataclass(frozen=True)
class AuthStatus:
    """How scheduled runs authenticate. Never carries the token."""

    mode: str  # "token": a stored long-lived token | "login": the interactive Claude login
    store: str
    location: str
    created_at: datetime | None
    expires_at: datetime | None
    days_left: int | None
    problems: tuple[str, ...]
    # The interactive login, when the caller read it (``auth status``, ``auth login``); None otherwise.
    login: LoginState | None = None

    @property
    def expiring(self) -> bool:
        return self.days_left is not None and self.days_left < EXPIRY_WARNING.days

    def expiry_text(self) -> str | None:
        """'expires in N days (about DATE)' / 'expired about N days ago (DATE)', or None when unknown."""
        if self.days_left is None or self.expires_at is None:
            return None
        if self.days_left >= 0:
            return f"expires in {count(self.days_left, 'day')} (about {self.expires_at:%Y-%m-%d})"
        return f"expired about {count(-self.days_left, 'day')} ago ({self.expires_at:%Y-%m-%d})"

    def describe(self, *, offer_setup: bool = True) -> str:
        if self.mode == "login":
            if not offer_setup:
                return "Scheduled runs use your interactive Claude login."
            return (
                f"Scheduled runs use your interactive Claude login, which expires. For unattended runs: {SETUP_COMMAND}"
            )
        if self.expires_at is None:
            return f"Scheduled runs use a long-lived token from {self.location} (expiry unknown)."
        return (
            f"Scheduled runs use a long-lived token from {self.location}, "
            f"created {self.created_at:%Y-%m-%d}, expires about {self.expires_at:%Y-%m-%d}."
        )

    def to_dict(self) -> dict:
        """``scoutctl auth status --json``, which the Mac app reads (versioned since #894)."""
        return {
            "schema_version": STATUS_SCHEMA_VERSION,
            "mode": self.mode,
            "store": self.store,
            "location": self.location,
            "created_at": iso_z(self.created_at) if self.created_at else None,
            "expires_at": iso_z(self.expires_at) if self.expires_at else None,
            "days_left": self.days_left,
            "expiring": self.expiring,
            "problems": list(self.problems),
            "login": self.login.to_dict() if self.login else None,
        }


def status(store: TokenStore | None = None, *, now: datetime | None = None) -> AuthStatus:
    store = store if store is not None else default_store()
    now = now or datetime.now(UTC)
    problems: list[str] = []
    try:
        has_token = store.exists()
    except OSError as e:
        has_token = False
        problems.append(f"can't check for a stored token in {store.location}: {e.strerror or e}")
    if has_token:
        try:
            if store.read() is None:
                has_token = False
        except OSError as e:
            problems.append(f"can't read the stored token from {store.location}: {e.strerror or e}")
    if not has_token:
        return AuthStatus("login", store.kind, store.location, None, None, None, tuple(problems))
    perm = store.permission_problem()
    if perm:
        problems.append(perm)
    created = _read_created_at(store.meta_path)
    expires = created + TOKEN_LIFETIME if created else None
    days_left = (expires - now).days if expires else None
    return AuthStatus("token", store.kind, store.location, created, expires, days_left, tuple(problems))


# --- how the last scheduled run signed in --------------------------------------------

SIGN_IN_RECORD = ".claude-sign-in.json"  # in .scout-logs/, written by claude-with-retry.sh
_SOURCE_TEXT = {
    "keychain": "the long-lived token from the macOS Keychain",
    "file": "the long-lived token from ~/.config/scout/claude-oauth-token",
    "environment": "CLAUDE_CODE_OAUTH_TOKEN from its environment",
    "login": "your interactive Claude login",
}


@dataclass(frozen=True)
class LastSignIn:
    at: datetime
    source: str  # keychain | file | environment | login | local (a model on this machine: no sign-in)
    token_unreadable: bool  # a stored token existed but the run couldn't read it

    def describe(self) -> str:
        if self.source == "local":
            return f"The last scheduled run ({iso_z(self.at)}) used a model on this machine and signed in to nothing."
        what = _SOURCE_TEXT.get(self.source, self.source)
        text = f"The last scheduled run ({iso_z(self.at)}) signed in with {what}"
        if self.token_unreadable:
            text += ", because it couldn't read the stored token"
        return text + "."


def last_sign_in(vault: Path) -> LastSignIn | None:
    """What ``scout/scripts/claude-with-retry.sh`` recorded for its last run, or None."""
    try:
        raw = json.loads((vault / ".scout-logs" / SIGN_IN_RECORD).read_text(encoding="utf-8"))
        at = datetime.fromtimestamp(int(raw["at"]), tz=UTC)
        source = str(raw["source"])
        unreadable = raw.get("token_unreadable") is True
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None
    return LastSignIn(at, source, unreadable)


# --- `scoutctl auth setup-token` ---------------------------------------------------

# How long `scoutctl auth setup-token` waits in all for the person: the question, the browser sign-in
# `claude setup-token` runs, and the paste (#928). Minutes, because a person signs in through a browser
# and may have to find a code; bounded, because a setup left in a terminal tab nobody looks at waited for
# days, holding the sign-in lock the app's "Sign in with Claude" needs. `--timeout` sets another.
SETUP_TIMEOUT_SECONDS = 30 * 60
# How often the watch looks at the clock and the parent.
_WATCH_TICK_SECONDS = 1.0
# How long the CLI gets to exit after SIGTERM before SIGKILL.
_STOP_GRACE_SECONDS = 3.0


class SetupInterrupted(Exception):
    """The setup stopped waiting: its time ran out (``reason`` "timeout") or the process that started it
    went away ("parent_gone")."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason

    def describe(self, timeout: float) -> str:
        if self.reason == "parent_gone":
            return "The process that started scoutctl auth setup-token went away; stopped, nothing stored."
        minutes = max(1, round(timeout / 60))
        return (
            f"Stopped after {count(minutes, 'minute')} with no token: nothing stored. Run {SETUP_COMMAND} "
            "again when you're ready, or give it longer with --timeout SECONDS."
        )


class SetupWatch:
    """Bounds what `scoutctl auth setup-token` waits on: a question, the CLI, a paste, a pipe (#928).

    While the block runs, a SIGALRM interval timer looks every ``_WATCH_TICK_SECONDS`` at the clock and at
    this process's parent. Past the time limit, or once the parent recorded at the start is no longer the
    parent (it exited, and launchd or init adopted this process), the tick raises SetupInterrupted, once,
    from whatever the main thread is blocked in. Nothing is stopped by name: whoever started a child
    stops it by its recorded pid (``_run_inherited``). Outside the main thread there is no timer, and the
    block runs unbounded as before. An interval timer the process already had is taken off for the block
    and put back after it, less the time the block took (as ``kb.edit`` does).

    ``held()`` keeps a due stop from landing inside a block (starting the CLI): it lands at the end.
    A tick can still land as the block ends, out of ``__exit__`` before the timer is stopped, so a caller
    also calls ``disarm()`` in a ``finally``: by then the tick that raised has marked the watch fired,
    and no later tick raises.
    """

    _active: SetupWatch | None = None

    def __init__(
        self,
        timeout: float,
        *,
        parent_pid: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        getppid: Callable[[], int] = os.getppid,
    ) -> None:
        if not (math.isfinite(timeout) and timeout > 0):
            raise ValueError(f"the setup's time limit must be a positive number of seconds, not {timeout!r}")
        self.timeout = timeout
        self._clock = clock
        self._getppid = getppid
        recorded = getppid() if parent_pid is None else parent_pid
        # Started by launchd or init itself: no parent to lose, only the time limit.
        self.parent_pid: int | None = None if recorded <= 1 else recorded
        self._deadline = 0.0
        self._fired = False
        self._holding = False
        self._pending: str | None = None
        self._armed = False
        self._previous: Any = None
        # The interval timer the process had before the block: (seconds left, interval), and when it was read.
        self._earlier = (0.0, 0.0)
        self._taken_at = 0.0

    def _due(self) -> str | None:
        if self._clock() >= self._deadline:
            return "timeout"
        if self.parent_pid is not None and self._getppid() != self.parent_pid:
            return "parent_gone"
        return None

    def _tick(self, _signum: int, _frame: FrameType | None) -> None:
        if self._fired:
            return
        reason = self._due()
        if reason is None:
            return
        if self._holding:
            self._pending = reason
            return
        self._fired = True
        raise SetupInterrupted(reason)

    def __enter__(self) -> SetupWatch:
        self._deadline = self._clock() + self.timeout
        if threading.current_thread() is not threading.main_thread():
            return self  # the timer is the process's, and only the main thread may set SIGALRM's handler
        # Take an earlier timer off first, in the one call that also says what it had left, and only then
        # put the handler in: that timer can't fire into this watch's handler.
        self._earlier = signal.setitimer(signal.ITIMER_REAL, 0)
        self._taken_at = time.monotonic()
        self._previous = signal.signal(signal.SIGALRM, self._tick)
        self._armed = True
        SetupWatch._active = self
        signal.setitimer(signal.ITIMER_REAL, _WATCH_TICK_SECONDS, _WATCH_TICK_SECONDS)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.disarm()

    def disarm(self) -> None:
        """Stop the timer, put SIGALRM's handler and any earlier timer back; idempotent. Nothing raises
        SetupInterrupted once this has begun."""
        self._fired = True
        if not self._armed:
            return
        self._armed = False
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, self._previous if self._previous is not None else signal.SIG_DFL)
        if SetupWatch._active is self:
            SetupWatch._active = None
        left, interval = self._earlier
        if left > 0:
            signal.setitimer(signal.ITIMER_REAL, max(left - (time.monotonic() - self._taken_at), 1e-6), interval)

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        self._holding = True
        try:
            yield
        finally:
            self._holding = False
        if self._pending is not None and not self._fired:
            self._fired = True
            raise SetupInterrupted(self._pending)


def _tty_state() -> Any:
    """This terminal's settings, to put back if the CLI is stopped while it has the terminal in raw mode."""
    import termios

    try:
        return termios.tcgetattr(0) if os.isatty(0) else None
    except (OSError, termios.error):  # termios.error is no OSError
        return None


def _restore_tty(state: Any) -> None:
    import termios

    if state is None:
        return
    with contextlib.suppress(OSError, termios.error):
        termios.tcsetattr(0, termios.TCSANOW, state)


def _stop_child(proc: subprocess.Popen[bytes]) -> None:
    """Stop the CLI this command started, by its recorded pid and never by name: SIGTERM, then SIGKILL.

    The pid is still ours until the child is reaped (``wait``), so it can't be someone else's by then.
    """
    if proc.poll() is not None:
        return
    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=_STOP_GRACE_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=_STOP_GRACE_SECONDS)


def _run_inherited(argv: list[str]) -> int:
    """Run ``argv`` on this terminal: `claude setup-token` signs in through a browser and prints the token.

    It keeps this terminal and process group, as before, so it can draw and read keys. Whatever stops the
    wait (the setup's time limit, its parent going away, Ctrl-C) stops it too, and the terminal's settings
    are put back.
    """
    watch = SetupWatch._active
    tty = _tty_state()
    proc: subprocess.Popen[bytes] | None = None
    try:
        with watch.held() if watch is not None else contextlib.nullcontext():
            proc = subprocess.Popen(argv)
        return proc.wait()
    except BaseException:
        if proc is not None:
            _stop_child(proc)
        _restore_tty(tty)
        raise


def _read_secret(prompt: str) -> str:
    import getpass

    return getpass.getpass(prompt)


def _has_terminal() -> bool:
    return os.isatty(0) and os.isatty(1)


def store_pasted(store: TokenStore, pasted: str, *, say: Callable[[str], None], now: datetime | None = None) -> int:
    """Normalise and store ``pasted``: 0 stored, 1 not a token, 2 couldn't write it."""
    try:
        token = normalize_token(pasted)
    except ValueError as e:
        say(f"Nothing stored: {e}.")
        return 1
    try:
        save_token(store, token, now=now)
    except OSError as e:
        say(f"Nothing stored: couldn't store the token at {store.location}: {e.strerror or e}")
        return 2
    say(status(store, now=now).describe())
    say("Scheduled runs use it from the next run on. Go back to your Claude login with: scoutctl auth clear")
    say(CONNECTORS_NOTE)
    return 0


def setup_token(
    store: TokenStore,
    *,
    claude_bin: str,
    interactive: bool,
    run: Callable[[list[str]], int],
    read_secret: Callable[[str], str],
    say: Callable[[str], None],
    confirm: Callable[[str], bool] | None = None,
    now: datetime | None = None,
    timeout: float = SETUP_TIMEOUT_SECONDS,
    parent_pid: int | None = None,
) -> int:
    """Run `claude setup-token`, then store the token the user pastes back. Returns the CLI's exit code.

    Says first that token runs lose the claude.ai connectors, and with ``confirm`` asks before going on.
    The question, the CLI and the paste together get ``timeout`` seconds, and stop if the process that
    started this one goes away (``SetupWatch``; ``parent_pid`` defaults to the parent now): then it says
    so and returns 1 with nothing stored. Storing the pasted token is never cut off.
    """
    if not interactive:
        say(
            "scoutctl auth setup-token needs a terminal: `claude setup-token` signs you in through your browser. "
            "On a host without one, run `claude setup-token` on a machine with a browser and pipe the token in: "
            "scoutctl auth setup-token --stdin"
        )
        return 2
    say(
        "Scheduled runs use your Claude login, which expires. `claude setup-token` signs you in through "
        "your browser and prints a token that lasts a year."
    )
    say(f"Scout keeps it in {store.location}, outside your vault, for scheduled runs.")
    say(CONNECTORS_WARNING)
    watch = SetupWatch(timeout, parent_pid=parent_pid)
    try:
        with watch:
            if confirm is not None and not confirm("Switch scheduled runs to a long-lived token anyway?"):
                say("Nothing changed; scheduled runs keep their current sign-in.")
                return 1
            try:
                code = run([claude_bin, "setup-token"])
            except OSError as e:
                say(f"Couldn't start {claude_bin}: {e.strerror or e}. Pass the claude CLI with --claude-bin.")
                return 2
            if code != 0:
                say(f"claude setup-token failed (exit {code}); nothing stored.")
                return 2
            try:
                pasted = read_secret("Paste the token it printed (input hidden): ")
            except (EOFError, KeyboardInterrupt):
                say("Cancelled; nothing stored.")
                return 1
    except SetupInterrupted as e:
        _say_quietly(say, e.describe(timeout))
        return 1
    finally:
        watch.disarm()  # a tick that landed as the block ended raised before __exit__ could stop the timer
    return store_pasted(store, pasted, say=say, now=now)


def store_piped(
    store: TokenStore,
    read: Callable[[], str],
    *,
    say: Callable[[str], None],
    timeout: float = SETUP_TIMEOUT_SECONDS,
    parent_pid: int | None = None,
    now: datetime | None = None,
) -> int:
    """`setup-token --stdin`: read a token made elsewhere with ``read``, then store it (``store_pasted``).

    A pipe that never closes is stopped like the interactive setup (``SetupWatch``): it says so and
    returns 1 with nothing stored.
    """
    watch = SetupWatch(timeout, parent_pid=parent_pid)
    try:
        with watch:
            pasted = read()
    except SetupInterrupted as e:
        _say_quietly(say, e.describe(timeout))
        return 1
    finally:
        watch.disarm()
    return store_pasted(store, pasted, say=say, now=now)


def _say_quietly(say: Callable[[str], None], message: str) -> None:
    """Say why the setup stopped; a terminal that is already gone (the parent closed it) isn't an error."""
    with contextlib.suppress(OSError, ValueError):
        say(message)
