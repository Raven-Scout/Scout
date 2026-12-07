"""Sign scheduled runs in to Claude in one step, for the Mac app's "Sign in with Claude" button (#894).

``scoutctl auth setup-token`` asks a person to copy the token ``claude setup-token`` prints and paste it
back. This module does that hand-off itself, so nobody sees or copies the token:

1. ``claude setup-token`` draws its screens with Ink, which needs a terminal (raw-mode stdin), so it
   can't run on plain pipes. ``sign_in`` runs it on a pseudo-terminal it owns. The CLI opens the
   browser itself and waits on a local callback; when the page shows a code instead, the caller
   passes it on through ``code_lines`` (``scoutctl auth sign-in`` reads them from its stdin).
2. The token is read from the CLI's success screen, in memory only.
3. ``verify_token`` makes one headless ``claude -p`` call with that token, the check #296 plans
   for the first-run setup.
4. Only a token that passed is stored (``claude_auth.save_token``), so a failed attempt leaves
   whatever scheduled runs used before.

The caller gets ``SignInEvent``s and one ``SignInResult``. Neither ever holds the token: every
message that came from the CLI goes through ``redact`` first, and the CLI's screen output is
never passed on. Versioned by ``SCHEMA_VERSION``: the app reads these as JSON lines.
"""

from __future__ import annotations

import contextlib
import os
import re
import select
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from scout import claude_auth

SCHEMA_VERSION = 1

# How long the browser sign-in may take before Scout gives up and stops the CLI.
SIGN_IN_TIMEOUT_SECONDS = 15 * 60
# The headless check: one short answer, no tools, no MCP servers, nothing saved.
VERIFY_TIMEOUT_SECONDS = 120
VERIFY_PROMPT = "Reply with the single word OK."
# Wide enough that neither the token nor the sign-in address wraps.
_PTY_COLUMNS = 2000
_PTY_ROWS = 50

# --- reading the CLI's screen --------------------------------------------------------

# CSI (colours, cursor moves), OSC (titles, hyperlinks) and the other two-byte escapes.
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
# What `claude setup-token` prints today; the header-line fallback below covers a new prefix.
_TOKEN_RE = re.compile(r"sk-ant-[a-z]{2,4}\d{2}-[A-Za-z0-9_-]{20,}")
_ANY_SECRET_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]+")
_TOKEN_HEADER = "Your OAuth token"
_SUCCESS_LINE = "Long-lived authentication token created"
_CODE_PROMPT = "Paste code here"
_URL_RE = re.compile(r"https://[^\s\"'<>]+")
_SIGN_IN_HOSTS = ("claude.ai", "claude.com", "anthropic.com")
# Terminal queries Ink may send while it starts; a real terminal answers them.
_QUERIES: dict[bytes, bytes] = {
    b"\x1b[6n": b"\x1b[1;1R",  # cursor position
    b"\x1b[c": b"\x1b[?62;22c",  # primary device attributes
    b"\x1b[0c": b"\x1b[?62;22c",
}
_ERROR_LINE = re.compile(r"(?:OAuth error|error|failed|denied|cancel)", re.IGNORECASE)


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def screen_lines(raw: str) -> list[str]:
    """The CLI's output as plain lines: escapes removed, carriage returns treated as line ends."""
    return [ln.strip() for ln in re.split(r"\r\n|\r|\n", strip_ansi(raw))]


def find_token(raw: str) -> str | None:
    """The token on the success screen, or None. Ink may redraw a screen, so the last one wins."""
    lines = screen_lines(raw)
    found = [m.group(0) for ln in lines for m in _TOKEN_RE.finditer(ln)]
    if found:
        return found[-1]
    # A token shape this module doesn't know yet: the first token-like line after the header.
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith(_TOKEN_HEADER):
            for candidate in lines[i + 1 : i + 4]:
                try:
                    return claude_auth.normalize_token(candidate)
                except ValueError:
                    continue
    return None


def find_sign_in_url(raw: str) -> str | None:
    """The sign-in address the CLI shows when the browser may not have opened, or None."""
    for line in reversed(screen_lines(raw)):
        for m in _URL_RE.finditer(line):
            url = m.group(0).rstrip(").,")
            host = url.split("/", 3)[2].split(":")[0] if url.count("/") >= 2 else ""
            if any(host == h or host.endswith("." + h) for h in _SIGN_IN_HOSTS) and "oauth" in url.lower():
                return url
    return None


def redact(text: str, *secrets: str | None) -> str:
    """``text`` with every token-like string, and each of ``secrets``, replaced by ``<token>``."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<token>")
    return _ANY_SECRET_RE.sub("<token>", text)


def last_error_line(raw: str, token: str | None = None) -> str | None:
    """The CLI's last line that reads like an error, redacted, for the result's details."""
    for line in reversed(screen_lines(raw)):
        if line and _ERROR_LINE.search(line) and _TOKEN_HEADER not in line:
            return redact(line, token)[:300]
    return None


# --- the headless check ----------------------------------------------------------------

_NETWORK_RE = re.compile(
    r"ENOTFOUND|ECONNRESET|ECONNREFUSED|ETIMEDOUT|FailedToOpenSocket|Unable to connect|getaddrinfo|"
    r"network|socket connection was closed",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class VerifyResult:
    """How one headless ``claude -p`` call went. Never carries the token."""

    ok: bool
    # ok | rejected (Claude refused the sign-in) | network | timed_out | no_claude | failed
    reason: str
    message: str

    def to_dict(self) -> dict:
        return {"ok": self.ok, "reason": self.reason, "message": self.message}


def _check_env(token: str | None) -> dict[str, str]:
    """The environment for the check: the token (when given) and no other Anthropic credential."""
    env = {k: v for k, v in os.environ.items() if k not in _CREDENTIAL_VARS}
    if token:
        env[claude_auth.ENV_VAR] = token
    return env


_CREDENTIAL_VARS = frozenset(
    {claude_auth.ENV_VAR, "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"}
)


def verify_argv(claude_bin: str) -> list[str]:
    return [
        claude_bin,
        "-p",
        VERIFY_PROMPT,
        "--output-format",
        "text",
        "--tools",
        "",
        "--strict-mcp-config",
        "--setting-sources",
        "project",
        "--no-session-persistence",
        "--disable-slash-commands",
    ]


def verify_token(
    token: str | None,
    *,
    claude_bin: str,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    timeout: float = VERIFY_TIMEOUT_SECONDS,
) -> VerifyResult:
    """One headless call that signs in with ``token`` (or, with None, the interactive login).

    It runs in an empty temporary folder with no MCP servers, tools or user settings, so it
    tests the sign-in and nothing else. Its output is read for the outcome and never passed on
    unredacted.
    """
    from scout.health import CLI_AUTH_FAILURE_ERE

    with tempfile.TemporaryDirectory(prefix="scout-sign-in-check-") as cwd:
        try:
            proc = run(
                verify_argv(claude_bin),
                cwd=cwd,
                env=_check_env(token),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return VerifyResult(False, "timed_out", f"Claude didn't answer within {int(timeout)} seconds.")
        except OSError as e:
            return VerifyResult(False, "no_claude", f"Couldn't start {claude_bin}: {e.strerror or e}")
    out = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    lines = [ln.strip() for ln in strip_ansi(out).splitlines() if ln.strip()]
    if proc.returncode == 0:
        return VerifyResult(True, "ok", "Claude answered a test question with this sign-in.")
    auth = re.compile(CLI_AUTH_FAILURE_ERE)
    rejected = next((ln for ln in lines if auth.search(ln)), None)
    if rejected:
        return VerifyResult(False, "rejected", redact(rejected, token)[:300])
    network = next((ln for ln in lines if _NETWORK_RE.search(ln)), None)
    if network:
        return VerifyResult(False, "network", redact(network, token)[:300])
    tail = redact(lines[-1], token)[:300] if lines else "no output"
    return VerifyResult(False, "failed", f"claude -p exited {proc.returncode}: {tail}")


# --- the sign-in ---------------------------------------------------------------------


@dataclass(frozen=True)
class SignInEvent:
    """Progress the caller can show. ``kind``: started | waiting_for_browser | code_prompt | verifying."""

    kind: str
    url: str | None = None

    def to_dict(self) -> dict:
        d: dict = {"schema_version": SCHEMA_VERSION, "event": self.kind}
        if self.url:
            d["url"] = self.url
        return d


@dataclass(frozen=True)
class SignInResult:
    """How the sign-in ended. Never carries the token.

    ``reason`` when not ok: no_claude | cancelled | timed_out | cli_failed (the CLI stopped without a
    token: declined in the browser, or an error) | no_token (it finished but Scout couldn't read the
    token) | verify_rejected | verify_failed (the check couldn't run: network, timeout) | store_failed.
    """

    ok: bool
    reason: str
    message: str
    status: claude_auth.AuthStatus
    verify: VerifyResult | None = None

    def to_dict(self) -> dict:
        d: dict = {
            "schema_version": SCHEMA_VERSION,
            "event": "done",
            "ok": self.ok,
            "reason": self.reason,
            "message": self.message,
            "status": self.status.to_dict(),
        }
        if self.verify is not None:
            d["verify"] = self.verify.to_dict()
        return d


@dataclass
class _Screen:
    """What the CLI has drawn so far (in memory only) and what was already reported."""

    raw: str = ""
    saw_url: str | None = None
    saw_code_prompt: bool = False
    events: list[SignInEvent] = field(default_factory=list)


class Cancelled(Exception):
    """The caller stopped the sign-in (``scoutctl auth sign-in`` got SIGTERM or SIGINT)."""


def _pty_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _CREDENTIAL_VARS}
    env["TERM"] = "xterm-256color"
    env["COLUMNS"] = str(_PTY_COLUMNS)
    env["LINES"] = str(_PTY_ROWS)
    return env


def _set_winsize(fd: int) -> None:
    import fcntl
    import struct
    import termios

    with contextlib.suppress(OSError):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", _PTY_ROWS, _PTY_COLUMNS, 0, 0))


# How long the CLI may take to exit once it has closed its terminal.
_EXIT_GRACE_SECONDS = 10.0


def _stop(proc: subprocess.Popen[bytes]) -> None:
    """Stop the CLI and anything it started (it runs in its own session)."""
    if proc.poll() is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(timeout=3)
            return
        except subprocess.TimeoutExpired:
            continue


def run_setup_token_on_pty(
    claude_bin: str,
    *,
    on_event: Callable[[SignInEvent], None],
    code_fd: int | None = None,
    timeout: float = SIGN_IN_TIMEOUT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[int | None, str]:
    """Run ``claude setup-token`` on a new pseudo-terminal until it exits.

    Returns ``(exit code, everything it drew)``; the exit code is None when it was stopped on
    the time limit. Lines read from ``code_fd`` (a code the sign-in page showed) are typed into
    the CLI. Raises OSError when the CLI can't start, Cancelled when a signal arrives.
    """
    import pty

    master, slave = pty.openpty()
    _set_winsize(slave)
    try:
        proc = subprocess.Popen(
            [claude_bin, "setup-token"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=_pty_env(),
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        os.close(master)
        os.close(slave)
        raise
    os.close(slave)
    screen = _Screen()
    deadline = clock() + timeout
    code_buf = b""
    try:
        on_event(SignInEvent("waiting_for_browser"))
        while True:
            if clock() > deadline:
                _stop(proc)
                return None, screen.raw
            watch = [master] + ([code_fd] if code_fd is not None else [])
            # select retries on EINTR by itself (PEP 475); a signal that should stop the sign-in
            # raises Cancelled from its handler instead.
            ready, _, _ = select.select(watch, [], [], 0.25)
            if master in ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:  # EIO: the CLI closed the terminal
                    chunk = b""
                if not chunk:
                    break
                for query, answer in _QUERIES.items():
                    if query in chunk:
                        with contextlib.suppress(OSError):
                            os.write(master, answer)
                screen.raw += chunk.decode("utf-8", errors="replace")
                _report(screen, on_event)
            if code_fd is not None and code_fd in ready:
                data = os.read(code_fd, 4096)
                if not data:
                    code_fd = None  # the caller closed it: nothing more to type
                else:
                    code_buf += data
                    while b"\n" in code_buf:
                        line, code_buf = code_buf.split(b"\n", 1)
                        code = line.strip()
                        if code:
                            os.write(master, code + b"\r")
            if proc.poll() is not None and master not in ready:
                break
        try:
            return proc.wait(timeout=_EXIT_GRACE_SECONDS), screen.raw
        except subprocess.TimeoutExpired:
            _stop(proc)
            return None, screen.raw
    except BaseException:
        _stop(proc)
        raise
    finally:
        with contextlib.suppress(OSError):
            os.close(master)


def _report(screen: _Screen, on_event: Callable[[SignInEvent], None]) -> None:
    tail = screen.raw[-20000:]
    url = find_sign_in_url(tail)
    if url and url != screen.saw_url:
        screen.saw_url = url
        on_event(SignInEvent("waiting_for_browser", url=url))
    if not screen.saw_code_prompt and _CODE_PROMPT in strip_ansi(tail):
        screen.saw_code_prompt = True
        on_event(SignInEvent("code_prompt"))


def sign_in(
    store: claude_auth.TokenStore,
    *,
    claude_bin: str,
    on_event: Callable[[SignInEvent], None],
    code_fd: int | None = None,
    setup: Callable[..., tuple[int | None, str]] = run_setup_token_on_pty,
    verify: Callable[..., VerifyResult] = verify_token,
    timeout: float = SIGN_IN_TIMEOUT_SECONDS,
    now: datetime | None = None,
) -> SignInResult:
    """The whole flow: browser sign-in on a pseudo-terminal, one headless check, then store.

    Nothing is stored unless the check passed, so a failure leaves the previous sign-in in place.
    """

    def done(ok: bool, reason: str, message: str, verified: VerifyResult | None = None) -> SignInResult:
        return SignInResult(ok, reason, message, claude_auth.status(store, now=now), verified)

    try:
        return _sign_in(
            store,
            claude_bin=claude_bin,
            on_event=on_event,
            code_fd=code_fd,
            setup=setup,
            verify=verify,
            timeout=timeout,
            now=now,
            done=done,
        )
    except Cancelled:
        return done(False, "cancelled", "The sign-in was cancelled; nothing changed.")


def _sign_in(
    store: claude_auth.TokenStore,
    *,
    claude_bin: str,
    on_event: Callable[[SignInEvent], None],
    code_fd: int | None,
    setup: Callable[..., tuple[int | None, str]],
    verify: Callable[..., VerifyResult],
    timeout: float,
    now: datetime | None,
    done: Callable[..., SignInResult],
) -> SignInResult:
    on_event(SignInEvent("started"))
    try:
        code, raw = setup(claude_bin, on_event=on_event, code_fd=code_fd, timeout=timeout)
    except OSError as e:
        return done(False, "no_claude", f"Couldn't start {claude_bin}: {e.strerror or e}")
    if code is None:
        return done(False, "timed_out", f"The sign-in didn't finish within {int(timeout // 60)} minutes.")
    token = find_token(raw)
    if token is None:
        error = last_error_line(raw)
        if code != 0 or _SUCCESS_LINE not in strip_ansi(raw):
            return done(False, "cli_failed", f"claude setup-token exited {code}" + (f": {error}" if error else "."))
        return done(False, "no_token", "claude setup-token finished, but Scout couldn't find the token it printed.")
    on_event(SignInEvent("verifying"))
    checked = verify(token, claude_bin=claude_bin)
    if not checked.ok:
        reason = "verify_rejected" if checked.reason == "rejected" else "verify_failed"
        return done(False, reason, f"The new sign-in didn't pass its check: {checked.message}", checked)
    try:
        claude_auth.save_token(store, token, now=now)
    except OSError as e:
        return done(False, "store_failed", f"Couldn't store the sign-in in {store.location}: {e.strerror or e}")
    return done(True, "ok", "Scheduled runs now sign in with a long-lived token.", checked)


def verify_document(status: claude_auth.AuthStatus, result: VerifyResult) -> dict:
    """``scoutctl auth verify --json``."""
    return {"schema_version": SCHEMA_VERSION, "mode": status.mode} | result.to_dict() | {"status": status.to_dict()}


def clear_document(removed: bool, status: claude_auth.AuthStatus, *, error: str | None = None) -> dict:
    """``scoutctl auth clear --json``."""
    doc: dict = {"schema_version": SCHEMA_VERSION, "removed": removed}
    if error is not None:
        doc["error"] = error
    return doc | {"status": status.to_dict()}


@contextlib.contextmanager
def cancel_on_signals() -> Iterator[None]:
    """Turn SIGTERM / SIGINT / SIGHUP into Cancelled, so the CLI is stopped before Scout exits."""

    def handler(_signum: int, _frame: object) -> None:
        raise Cancelled

    previous = {s: signal.signal(s, handler) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    try:
        yield
    finally:
        for s, h in previous.items():
            signal.signal(s, h)


def claude_bin_or_default(explicit: str = "", *, home: Path | None = None) -> str:
    from scout.scripts.bootstrap import resolve_claude_bin

    return resolve_claude_bin(explicit, home=home)
