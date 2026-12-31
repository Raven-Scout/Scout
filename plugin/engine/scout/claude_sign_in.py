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
import errno
import os
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from scout import claude_auth

SCHEMA_VERSION = 1

# How long the browser sign-in may take before Scout gives up and stops the CLI.
SIGN_IN_TIMEOUT_SECONDS = 15 * 60
# After the CLI exits, how long Scout reads what it drew last (a child it left behind could keep
# writing forever).
_DRAIN_SECONDS = 2.0
# A CLI that printed its token and then draws nothing for this long is done, even if it hasn't exited.
_SETTLED_SECONDS = 3.0
# The headless check: one short answer, no tools, no local MCP servers, nothing saved.
VERIFY_TIMEOUT_SECONDS = 120
VERIFY_PROMPT = "Reply with the single word OK."
# The cheapest model every Claude plan has: the check is about the sign-in, not the answer.
VERIFY_MODEL = "haiku"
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
_HOSTNAME_RE = re.compile(r"[a-z0-9.-]+")
# Cursor moves and erases (CUU..CHA, CUP, ED, EL, HVP): Ink redraws with them, so text drawn after one
# starts a new piece of the screen. Treated as line breaks before the other escapes are dropped.
_CURSOR_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[A-HJKf]")
_TOKEN_CHARS = re.compile(r"[A-Za-z0-9_-]+")
# A lone word ("Store", from a redraw) rather than the random rest of a wrapped token.
_PLAIN_WORD = re.compile(r"[A-Za-z]{4,}")
# A token of a shape this module doesn't know yet must at least be this long (today's are ~108).
_MIN_NOVEL_TOKEN = 80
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
    """The CLI's output as plain lines: cursor moves and carriage returns end a line, escapes go."""
    return [ln.strip() for ln in re.split(r"\r\n|\r|\n", strip_ansi(_CURSOR_ESCAPE.sub("\n", raw)))]


def _token_line(lines: list[str], i: int, *, novel: bool) -> str | None:
    """``lines[i]`` when it is a whole token, alone on its line and not cut off by a wrap; else None."""
    line = lines[i]
    if not _TOKEN_RE.fullmatch(line):
        if not novel or len(line) < _MIN_NOVEL_TOKEN or not _TOKEN_CHARS.fullmatch(line):
            return None
    following = next((ln for ln in lines[i + 1 :] if ln), "")
    if _TOKEN_CHARS.fullmatch(following) and not _PLAIN_WORD.fullmatch(following):
        return None  # the next line could be the rest of a wrapped token: ambiguous
    return line


def find_token(raw: str) -> str | None:
    """The token on the success screen, or None when there is none or it's ambiguous.

    The token is the first non-empty line under the last "Your OAuth token" header (Ink may redraw
    a screen), and must be the whole line: ``sk-ant-`` shaped, or, for a shape this module doesn't
    know yet, at least ``_MIN_NOVEL_TOKEN`` token characters. Without a header, a whole-line
    ``sk-ant-`` token counts only if every one on the screen is the same. A wrong pick would still
    fail the check before anything is stored; None makes the failure say what happened.
    """
    lines = screen_lines(raw)
    headers = [i for i, ln in enumerate(lines) if ln.startswith(_TOKEN_HEADER)]
    if headers:
        after = next((j for j in range(headers[-1] + 1, len(lines)) if lines[j]), None)
        return _token_line(lines, after, novel=True) if after is not None else None
    found = {t for i in range(len(lines)) if (t := _token_line(lines, i, novel=False))}
    return found.pop() if len(found) == 1 else None


def find_sign_in_url(raw: str) -> str | None:
    """The sign-in address the CLI shows when the browser may not have opened, or None."""
    for line in reversed(screen_lines(raw)):
        for m in _URL_RE.finditer(line):
            url = m.group(0).rstrip(").,")
            if is_sign_in_url(url) and "oauth" in url.lower():
                return url
    return None


def is_sign_in_url(url: str) -> bool:
    """True for an https address on claude.ai, claude.com or anthropic.com (or a subdomain), with no
    user or password part. The app's ``ClaudeSignIn.signInPage`` applies the same rule."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        parts.port  # noqa: B018 - raises ValueError on a port that isn't a number
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return False
    if not _HOSTNAME_RE.fullmatch(host):
        return False
    return any(host == h or host.endswith("." + h) for h in _SIGN_IN_HOSTS)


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
class ClaudeAIConnectors:
    """The claude.ai connectors a check's sign-in was offered, from the call's ``init`` message.

    ``servers``: the ``claude.ai <Name>`` MCP servers it listed, in any state (connected, still
    connecting, needing auth); ``tools``: the ``mcp__claude_ai_*`` tools. A token from
    ``claude setup-token`` gets none (Claude Code loads them only for a subscription login), and
    scheduled runs that sign in with it get none either (``scout.claude_ai_offer``).
    """

    servers: int
    tools: int

    @property
    def loaded(self) -> bool:
        return self.servers > 0 or self.tools > 0

    def to_dict(self) -> dict[str, Any]:
        return {"loaded": self.loaded, "servers": self.servers, "tools": self.tools}

    def describe(self) -> str:
        if self.loaded:
            return f"This sign-in loads your claude.ai connectors ({self.servers} offered)."
        return (
            "This sign-in loads none of your claude.ai connectors (Granola, Slack, Gmail…): "
            "scheduled runs that use it can't reach them."
        )


@dataclass(frozen=True)
class VerifyResult:
    """How one headless ``claude -p`` call went. Never carries the token.

    ``connectors`` is what the call's sign-in was offered of the user's claude.ai connectors; None
    when it wasn't counted: the call failed, or it checked the interactive login, which runs with
    no MCP servers at all.
    """

    ok: bool
    # ok | rejected (Claude refused the sign-in) | network | timed_out | no_claude | failed
    reason: str
    message: str
    connectors: ClaudeAIConnectors | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "message": self.message,
            "claude_ai_connectors": self.connectors.to_dict() if self.connectors is not None else None,
        }


# Variables that change which credential Claude Code uses or where its requests go. With any of them
# set, the check could pass without the new token (an API key, Bedrock, Vertex, Foundry, --bare) or
# send the token somewhere other than Anthropic (a base URL, extra trusted CAs, injected Node code,
# plugin hooks). Prefixes catch the ones Claude Code adds later in the same families.
#
# Proxies (HTTP(S)_PROXY, ALL_PROXY, NO_PROXY) are kept: on a network that only reaches claude.ai
# through one, the sign-in can't work without them. A CONNECT proxy only ever sees TLS, and every way
# to make the CLI trust another certificate (NODE_EXTRA_CA_CERTS, NODE_TLS_REJECT_UNAUTHORIZED,
# NODE_OPTIONS, SSL_CERT_FILE, SSL_CERT_DIR) is still dropped, so it can't read the token.
_REROUTE_PREFIXES = (
    "ANTHROPIC_",  # API key, auth token, base URLs (incl. Bedrock/Vertex/Foundry), custom headers, model
    "CLAUDE_CODE_USE_",  # CLAUDE_CODE_USE_BEDROCK / _VERTEX / _FOUNDRY
    "CLAUDE_CODE_SKIP_",  # CLAUDE_CODE_SKIP_BEDROCK_AUTH / _VERTEX_AUTH / _FOUNDRY_AUTH
    "CLAUDE_CODE_OAUTH_",  # the token itself and its file-descriptor variant
    "CLAUDE_CODE_CLIENT_",  # mTLS client certificate and key
    "AWS_",  # Bedrock credentials and AWS_BEARER_TOKEN_BEDROCK
    "CLOUD_ML_",  # Vertex region
    "VERTEX_REGION_",
    "NODE_",  # NODE_OPTIONS (--require), NODE_EXTRA_CA_CERTS, NODE_TLS_REJECT_UNAUTHORIZED
)
_REROUTE_VARS = frozenset(
    {
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "CLAUDE_CODE_SIMPLE",  # the same as --bare, which never reads CLAUDE_CODE_OAUTH_TOKEN
        "CLAUDE_CODE_PLUGIN_DIRS",  # its plugins' hooks would run with the token in their environment
        "GOOGLE_APPLICATION_CREDENTIALS",
        "CLAUDE_CODE_API_KEY_HELPER_TTL_MS",
        "DISABLE_TELEMETRY_PROXY",
    }
)


def _rerouting(name: str) -> bool:
    upper = name.upper()  # some are honoured in either case (ssl_cert_file)
    return upper in _REROUTE_VARS or upper.startswith(_REROUTE_PREFIXES)


def _clean_env() -> dict[str, str]:
    """This process's environment without any credential, provider, base-URL or trust variable."""
    return {k: v for k, v in os.environ.items() if not _rerouting(k)}


# How long any MCP server may take to start inside the token check (ms; Claude Code's MCP_TIMEOUT).
VERIFY_MCP_TIMEOUT_MS = "5000"


def _check_env(token: str | None, *, config_dir: str | None = None) -> dict[str, str]:
    """The environment for the check: the token (when given) and nothing that reroutes or replaces it.

    ``config_dir`` becomes CLAUDE_CONFIG_DIR. Claude Code ranks cloud providers, API keys and an
    apiKeyHelper above CLAUDE_CODE_OAUTH_TOKEN (which in turn outranks the subscription login), so an
    API key or apiKeyHelper saved in the usual config could answer in the token's place; an empty
    folder of its own has none, and the check writes nothing to the usual one.
    """
    env = _clean_env()
    if token:
        env[claude_auth.ENV_VAR] = token
    if config_dir:
        env["CLAUDE_CONFIG_DIR"] = config_dir
    if token:
        # The token check runs without --strict-mcp-config (``verify_argv``), so an MCP server an
        # administrator manages for the whole Mac could start in it: give each one 5 s, not the
        # check's whole 120 s.
        env["MCP_TIMEOUT"] = VERIFY_MCP_TIMEOUT_MS
    return env


def verify_argv(claude_bin: str, *, count_connectors: bool = False) -> list[str]:
    """The check's command line. ``stream-json`` so its ``init`` message says what it was offered.

    ``count_connectors`` leaves out ``--strict-mcp-config``: it also hides claude.ai connectors
    (measured 2026-12-08: a subscription login under it lists none of its 53), and no flag keeps
    the one without the other. Only for the token check: its config folder and cwd are empty, so
    no MCP server of the user's can start; one an administrator manages for the whole Mac still
    could, and ``_check_env`` caps its start at ``VERIFY_MCP_TIMEOUT_MS``.
    """
    return [
        claude_bin,
        "-p",
        VERIFY_PROMPT,
        "--output-format",
        "stream-json",
        "--verbose",
        "--tools",
        "",
        *([] if count_connectors else ["--strict-mcp-config"]),
        "--setting-sources",
        "project",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--model",
        VERIFY_MODEL,
    ]


@dataclass
class _CallOutput:
    """The check's stream-json output, read: its text lines, its init counts and its result."""

    lines: list[str]
    connectors: ClaudeAIConnectors | None
    result_error: bool


def _message_text(row: dict[str, Any]) -> list[str]:
    msg = row.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return []
    return [str(b.get("text")) for b in content if isinstance(b, dict) and b.get("type") == "text" and b.get("text")]


def read_call_output(stdout: str, stderr: str) -> _CallOutput:
    """The text a person would have seen, the claude.ai connectors in ``init``, and whether the
    ``result`` message reports an error. A line that isn't stream-json is kept as text."""
    import json

    from scout import claude_ai_offer

    lines: list[str] = []
    connectors: ClaudeAIConnectors | None = None
    result_error = False
    for raw in strip_ansi(f"{stdout}\n{stderr}").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if not isinstance(row, dict):
            lines.append(line)
            continue
        kind = row.get("type")
        if kind == "system" and row.get("subtype") == "init":
            servers = row.get("mcp_servers")
            tools = row.get("tools")
            server_names = (
                [str(x.get("name", "")) for x in servers if isinstance(x, dict)] if isinstance(servers, list) else []
            )
            tool_names = [x for x in tools if isinstance(x, str)] if isinstance(tools, list) else []
            connectors = ClaudeAIConnectors(
                servers=sum(1 for n in server_names if n.startswith(claude_ai_offer.SERVER_PREFIX)),
                tools=sum(1 for n in tool_names if n.startswith(claude_ai_offer.TOOL_PREFIX)),
            )
        elif kind == "assistant":
            lines.extend(_message_text(row))
        elif kind == "result":
            result_error = row.get("is_error") is True
            if isinstance(row.get("result"), str) and row["result"].strip():
                lines.append(row["result"].strip())
    return _CallOutput(lines, connectors, result_error)


def verify_token(
    token: str | None,
    *,
    claude_bin: str,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    timeout: float = VERIFY_TIMEOUT_SECONDS,
) -> VerifyResult:
    """One headless call that signs in with ``token`` (or, with None, the interactive login).

    It runs in an empty temporary folder with no tools or user settings, so it tests the sign-in
    and nothing else. With a token it also gets an empty config folder of its own (removed
    afterwards): no API key or apiKeyHelper saved in the usual one can answer in the token's place,
    and the check writes nothing there. That folder holds no MCP server either, so the token's
    check runs without ``--strict-mcp-config`` and counts the claude.ai connectors the token is
    offered (``VerifyResult.connectors``); the login's check keeps it and runs with no MCP server.
    Managed settings, which only an administrator can install, still apply. Its output is read for
    the outcome and never passed on unredacted.
    """
    from scout.health import CLI_AUTH_FAILURE_ERE

    with contextlib.ExitStack() as stack:
        cwd = stack.enter_context(tempfile.TemporaryDirectory(prefix="scout-sign-in-check-"))
        # mkdtemp makes it 0700. Only with a token: without one the check is of the login itself.
        config = (
            stack.enter_context(tempfile.TemporaryDirectory(prefix="scout-sign-in-config-", ignore_cleanup_errors=True))
            if token
            else None
        )
        try:
            proc = run(
                verify_argv(claude_bin, count_connectors=bool(token)),
                cwd=cwd,
                env=_check_env(token, config_dir=config),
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
    out = read_call_output(proc.stdout or "", proc.stderr or "")
    lines = out.lines
    if proc.returncode == 0 and not out.result_error:
        # Counted only for a token: the login's check runs with --strict-mcp-config (no MCP at all).
        return VerifyResult(
            True, "ok", "Claude answered a test question with this sign-in.", out.connectors if token else None
        )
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

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "event": self.kind}
        if self.url:
            d["url"] = self.url
        return d


@dataclass(frozen=True)
class SignInResult:
    """How the sign-in ended. Never carries the token.

    ``reason`` when not ok: no_claude | cancelled | timed_out | cli_failed (the CLI stopped without a
    token: declined in the browser, or an error) | no_token (it finished but Scout couldn't read the
    token) | verify_rejected | verify_failed (the check couldn't run: network, timeout; ``verify``
    says which) | store_failed | busy (another sign-in or ``auth clear`` holds the lock) | lock_failed
    (the lock file is a link or can't be made) | cli_stuck (the CLI couldn't be stopped and reaped).
    """

    ok: bool
    reason: str
    message: str
    status: claude_auth.AuthStatus
    verify: VerifyResult | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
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


@dataclass
class _CancelGate:
    """Whether a stop signal still cancels the sign-in (see ``cancel_on_signals``)."""

    deferred: bool = False
    # While ``holding``, a stop signal is only noted (``held``) and cancels when the hold ends.
    holding: bool = False
    held: bool = False


_GATE = _CancelGate()


@contextlib.contextmanager
def _cancel_held() -> Iterator[None]:
    """A stop signal that arrives in this block cancels at its end instead of inside it.

    For starting the CLI: a Cancel raised between the fork and Scout taking charge of the new
    process would leave the CLI (``claude setup-token``, ``claude auth login``) running with nobody to stop it.
    """
    _GATE.holding = True
    try:
        yield
    except BaseException:
        _GATE.held = False  # the block failed, and that is what gets reported: no stale Cancel later
        raise
    finally:
        _GATE.holding = False
    if _GATE.held and not _GATE.deferred:
        _GATE.held = False
        _GATE.deferred = True
        raise Cancelled


def defer_cancel() -> None:
    """From here on a stop signal no longer cancels: the sign-in finishes and says how it ended.

    Called once the check has passed (the store must not be cut off and then reported as "nothing
    changed") and before any result is built (so a second signal can't lose the done line).
    """
    _GATE.deferred = True


def _pty_env() -> dict[str, str]:
    env = _clean_env()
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


class _ExitWatch:
    """Whether the CLI has exited, without reaping it.

    Until it is reaped its pid can't be reused, so its process group (the CLI runs in its own
    session) can still be killed safely; reaping comes after. Linux has ``waitid(WNOWAIT)``; macOS
    Python has no ``os.waitid``, so there a kqueue exit note says the same.
    """

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._gone = False
        # Something else reaped the CLI (SIGCHLD set to SIG_IGN, or another waiter): its pid, and so
        # its group id, may already belong to another process, so the group is never signalled.
        self.reaped_elsewhere = False
        self._kq: Any = None
        # The kqueue lines run on the macOS test leg; coverage is measured on Linux, which has waitid.
        if sys.platform == "darwin":  # pragma: no cover - macOS
            kq = select.kqueue()
            note = select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD, fflags=select.KQ_NOTE_EXIT)
            try:
                kq.control([note], 0)
            except OSError:  # ESRCH: it has already exited
                kq.close()
                self._gone = True
                self.reaped_elsewhere = not _still_a_zombie(pid)
            else:
                self._kq = kq

    def exited(self) -> bool:
        if not self._gone:
            if sys.platform == "darwin":  # pragma: no cover - macOS
                if self._kq is not None and self._kq.control(None, 1, 0):
                    self._gone = True
                    self.reaped_elsewhere = not _still_a_zombie(self.pid)
            else:
                try:
                    self._gone = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
                except ChildProcessError:
                    self._gone = self.reaped_elsewhere = True
        return self._gone

    def close(self) -> None:
        if self._kq is not None:  # pragma: no cover - macOS
            self._kq.close()
            self._kq = None


def _still_a_zombie(pid: int) -> bool:  # pragma: no cover - macOS
    """After its exit, whether our unreaped child still holds ``pid`` (signal 0 reaches a zombie).

    False means someone else reaped it. A pid already reused by then reads as True: macOS offers
    no way to look without reaping, and that window is the time between two system calls.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # EPERM: someone else's process now has it
        return False
    return True


def _kill_group(pid: int, sig: int) -> None:
    with contextlib.suppress(OSError):  # ESRCH / EPERM: nothing left in it
        os.killpg(pid, sig)


def _end(proc: subprocess.Popen[bytes], watch: _ExitWatch) -> int | None:
    """Stop the CLI, then anything it left running in its group, then reap it.

    SIGTERM first while the CLI itself still runs (3 s to exit), then SIGKILL to the whole group
    whether or not it has: a child it left behind must not outlive the sign-in. The group is killed
    before the CLI is reaped, so its group id can't have been handed to anyone else.
    """
    if proc.returncode is not None:  # already reaped: its group id may belong to someone else now
        return proc.returncode
    if not watch.exited():
        _kill_group(proc.pid, signal.SIGTERM)
        end = time.monotonic() + 3
        while not watch.exited() and time.monotonic() < end:
            time.sleep(0.05)
    if not watch.reaped_elsewhere:
        _kill_group(proc.pid, signal.SIGKILL)
    try:
        return proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        return None


class CliStuck(Exception):
    """The CLI (``claude setup-token``, ``claude auth login``) was told to stop and couldn't be reaped within a few
    seconds."""


def run_setup_token_on_pty(
    claude_bin: str,
    *,
    on_event: Callable[[SignInEvent], None],
    code_fd: int | None = None,
    timeout: float = SIGN_IN_TIMEOUT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[int | None, str]:
    """Run ``claude setup-token`` on a new pseudo-terminal until it exits (:func:`run_cli_on_pty`).

    Settled once it has printed its success line and a whole token: the token is complete, and
    the check decides whether it works.
    """
    return run_cli_on_pty(
        [claude_bin, "setup-token"],
        on_event=on_event,
        settled=_token_settled,
        code_fd=code_fd,
        timeout=timeout,
        clock=clock,
    )


def run_cli_on_pty(
    argv: list[str],
    *,
    on_event: Callable[[SignInEvent], None],
    settled: Callable[[str], bool],
    reply: tuple[str, bytes] | None = None,
    code_fd: int | None = None,
    timeout: float = SIGN_IN_TIMEOUT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[int | None, str]:
    """Run a browser sign-in CLI (``argv``) on a new pseudo-terminal until it exits.

    Returns ``(exit code, everything it drew)``; the exit code is None when it was stopped on
    the time limit. A CLI whose screen is ``settled`` (its success is on screen, all Scout needs)
    and that then draws nothing for ``_SETTLED_SECONDS`` is stopped and counted as done (0).
    ``reply = (marker, data)``: the first time ``marker`` shows on the screen, ``data`` is typed
    into the CLI once (``claude auth login`` waits for Enter after its success line). Lines read
    from ``code_fd`` (a code the sign-in page showed) are typed into the CLI. Raises OSError when
    the CLI can't start, Cancelled when a signal arrives. Nothing the CLI started outlives the run:
    its process group is killed at the end, however the run ends.

    This process keeps its own handle on the terminal's CLI side until the CLI has exited: macOS
    throws away output not yet read once the last handle on that side closes, and the CLI prints
    its token and exits at once. So the end of the run is the CLI's exit, not the terminal closing,
    and what it drew last is read after it exits, for at most ``_DRAIN_SECONDS``.
    """
    import pty

    master, slave = pty.openpty()
    proc: subprocess.Popen[bytes] | None = None
    exited: _ExitWatch | None = None
    try:
        _set_winsize(slave)
        with _cancel_held():  # a Cancel now waits until the CLI is one this function will stop
            proc = subprocess.Popen(
                argv,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=_pty_env(),
                start_new_session=True,
                close_fds=True,
            )
            exited = _ExitWatch(proc.pid)
        screen = _Screen()
        deadline = clock() + timeout
        last_drawn = clock()
        code_buf = b""
        replied = reply is None
        on_event(SignInEvent("waiting_for_browser"))
        while True:
            if clock() > deadline:
                # Reported as timed_out even if the CLI then can't be reaped (_end gives None): the time
                # limit is what ended it. A Cancel likewise stays "cancelled" (the except below).
                _end(proc, exited)
                return None, screen.raw
            if clock() - last_drawn >= _SETTLED_SECONDS and settled(screen.raw):
                # It said it succeeded and then sat there: done, whatever stopping it made it exit with.
                _ended(_end(proc, exited))
                return 0, screen.raw
            watch = [master] + ([code_fd] if code_fd is not None else [])
            # select retries on EINTR by itself (PEP 475); a signal that should stop the sign-in
            # raises Cancelled from its handler instead.
            ready, _, _ = select.select(watch, [], [], 0.25)
            if master in ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:  # EIO: the terminal is gone
                    chunk = b""
                for query, answer in _QUERIES.items():
                    if query in chunk:
                        with contextlib.suppress(OSError):
                            os.write(master, answer)
                if chunk:
                    last_drawn = clock()
                screen.raw += chunk.decode("utf-8", errors="replace")
                _report(screen, on_event)
                if not replied and reply is not None and reply[0] in strip_ansi(screen.raw[-20000:]):
                    replied = True
                    with contextlib.suppress(OSError):  # it already exited: the exit check below sees it
                        os.write(master, reply[1])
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
            if exited.exited():
                # What it drew just before exiting; a child it left writing can't hold this open.
                _drain(master, screen, on_event, until=min(clock() + _DRAIN_SECONDS, deadline), clock=clock)
                return _ended(_end(proc, exited)), screen.raw
    except CliStuck:  # _end already ran and couldn't reap it: a second try would only wait again
        raise
    except BaseException:
        if proc is not None and exited is not None:
            _end(proc, exited)
        elif proc is not None:  # started, but the exit watch couldn't be set up (EMFILE, ENOMEM)
            # Not reaped yet, so its group id is still its own.
            _kill_group(proc.pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3)
        raise
    finally:
        if exited is not None:
            exited.close()
        for fd in (master, slave):
            with contextlib.suppress(OSError):
                os.close(fd)


def _ended(code: int | None) -> int:
    """The exit code ``_end`` reaped, or CliStuck when it couldn't reap the CLI."""
    if code is None:
        raise CliStuck
    return code


def _token_settled(raw: str) -> bool:
    """``claude setup-token`` has said it made the token and Scout can read all of it."""
    return _SUCCESS_LINE in strip_ansi(raw[-20000:]) and find_token(raw) is not None


def _drain(
    master: int,
    screen: _Screen,
    on_event: Callable[[SignInEvent], None],
    *,
    until: float,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Read what is left on the terminal after the CLI exited: until 0.2 s pass with nothing new,
    and never past ``until``."""
    while (left := until - clock()) > 0:
        ready, _, _ = select.select([master], [], [], min(0.2, left))
        if not ready:
            return
        try:
            chunk = os.read(master, 65536)
        except OSError:  # EIO: nothing more
            return
        if not chunk:
            return
        screen.raw += chunk.decode("utf-8", errors="replace")
        _report(screen, on_event)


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
        defer_cancel()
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
    except CliStuck:
        return done(False, "cli_stuck", "claude setup-token didn't stop when Scout ended it; nothing changed.")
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
    defer_cancel()
    try:
        claude_auth.save_token(store, token, now=now)
    except OSError as e:
        return done(False, "store_failed", f"Couldn't store the sign-in in {store.location}: {e.strerror or e}")
    return done(True, "ok", "Scheduled runs now sign in with a long-lived token.", checked)


BUSY_MESSAGE = "Another sign-in is already under way; nothing changed."
CLEAR_BUSY_MESSAGE = "A sign-in is under way; nothing removed. Try again when it has finished."


def refused_result(store: claude_auth.TokenStore, refusal: LockRefusal, *, now: datetime | None = None) -> SignInResult:
    """What ``scoutctl auth sign-in`` says when it couldn't take the lock (busy, or lock_failed)."""
    defer_cancel()
    return SignInResult(False, refusal.reason, refusal.message, claude_auth.status(store, now=now))


def verify_document(status: claude_auth.AuthStatus, result: VerifyResult) -> dict[str, Any]:
    """``scoutctl auth verify --json``."""
    return {"schema_version": SCHEMA_VERSION, "mode": status.mode} | result.to_dict() | {"status": status.to_dict()}


def clear_document(
    removed: bool,
    status: claude_auth.AuthStatus,
    *,
    error: str | None = None,
    busy: bool = False,
    lock_failed: bool = False,
) -> dict[str, Any]:
    """``scoutctl auth clear --json``. ``busy``: a sign-in is under way; ``lock_failed``: the lock
    file can't be used (``error`` names it). Either way nothing was touched."""
    doc: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "removed": removed}
    if busy:
        doc["busy"] = True
    if lock_failed:
        doc["lock_failed"] = True
    if error is not None:
        doc["error"] = error
    return doc | {"status": status.to_dict()}


@contextlib.contextmanager
def cancel_on_signals() -> Iterator[None]:
    """Turn SIGTERM / SIGINT / SIGHUP into Cancelled, so the CLI is stopped before Scout exits.

    Only the first signal cancels, and only until ``defer_cancel``: after that (or after the first
    one) signals are ignored, so the store and the done line are always written whole.
    """
    _GATE.deferred = False
    _GATE.holding = False
    _GATE.held = False

    def handler(_signum: int, _frame: object) -> None:
        if _GATE.deferred:
            return
        if _GATE.holding:
            _GATE.held = True
            return
        _GATE.deferred = True
        raise Cancelled

    previous = {s: signal.signal(s, handler) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    try:
        yield
    finally:
        for s, h in previous.items():
            signal.signal(s, h)
        _GATE.deferred = False
        _GATE.holding = False
        _GATE.held = False


@dataclass(frozen=True)
class LockRefusal:
    """Why ``sign_in_lock`` wasn't taken. ``reason``: busy | lock_failed."""

    reason: str
    message: str


@contextlib.contextmanager
def sign_in_lock(path: Path) -> Iterator[LockRefusal | None]:
    """An exclusive lock for changing the stored sign-in: None when held, else why not (another
    ``scoutctl auth sign-in`` or ``clear`` has it, or the lock file is unsafe or can't be made).
    Released when the block ends or the process dies.
    """
    import fcntl

    from scout import safe_write

    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fh = safe_write.open_lock(path)  # refuses a planted link, dangling or not
    except safe_write.UnsafeFileError as e:
        yield unsafe_lock_refusal(path, e.why)
        return
    except OSError as e:
        yield LockRefusal("lock_failed", _lock_error_message(path, e))
        return
    with fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield LockRefusal("busy", BUSY_MESSAGE)
            return
        yield None


def _lock_error_message(path: Path, e: OSError) -> str:
    """Why the lock at ``path`` couldn't be made or opened, and what to do, by the error."""
    what = e.strerror or str(e)
    if e.errno in (errno.EACCES, errno.EPERM):  # permissions, a locked file or a privacy setting
        return f"Scout wasn't allowed to make the sign-in lock at {path}: {what}."
    if e.errno == errno.EROFS:
        return f"Scout can't write to the disk for the sign-in lock at {path}: {what}."
    if e.errno in (errno.ENOSPC, errno.EDQUOT):
        return f"The disk for the sign-in lock at {path} is full ({what}). Free some space, then try again."
    if e.errno in (errno.EEXIST, errno.ENOTDIR, errno.EISDIR):
        return (
            f"Something at {_in_the_way(path)} is in the way of the sign-in lock at {path} ({what}). "
            "Move it, then try again."
        )
    return f"Couldn't use the sign-in lock at {path}: {what}. Try again."


def _in_the_way(path: Path) -> Path:
    """What blocks the lock: the nearest existing name above it that isn't a folder (a file where
    one should be), else the lock's own name (a folder there, for EISDIR)."""
    for above in (path.parent, *path.parent.parents):
        try:
            mode = above.stat().st_mode  # a link to a folder is a folder, as mkdir sees it
        except FileNotFoundError:
            if above.is_symlink():  # a link to nothing
                return above
            continue  # not there yet: look further up
        except OSError:  # pragma: no cover - a folder above that can't be looked at
            continue
        return path if stat.S_ISDIR(mode) else above
    return path  # pragma: no cover - the root folder is always there


def unsafe_lock_refusal(path: Path, why: str) -> LockRefusal:
    """The refusal for a lock name holding ``why`` (a symlink, a hard link, …) instead of a file."""
    return LockRefusal(
        "lock_failed", f"The sign-in lock at {path} is {why}, not a plain file. Remove it and try again."
    )


LOCK_FILENAME = "claude-sign-in.lock"


def lock_path(store: claude_auth.TokenStore) -> Path:
    """Beside the token's record, so the sign-in and ``auth clear`` agree on it."""
    return store.meta_path.parent / LOCK_FILENAME


@contextlib.contextmanager
def no_core_dumps() -> Iterator[None]:
    """No core file while the token is in this process's memory (or its children's)."""
    import resource

    try:
        previous = resource.getrlimit(resource.RLIMIT_CORE)
        resource.setrlimit(resource.RLIMIT_CORE, (0, previous[1]))
    except (OSError, ValueError):
        yield
        return
    try:
        yield
    finally:
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_CORE, previous)


def claude_bin_or_default(explicit: str = "", *, home: Path | None = None) -> str:
    from scout.scripts.bootstrap import resolve_claude_bin

    return resolve_claude_bin(explicit, home=home)
