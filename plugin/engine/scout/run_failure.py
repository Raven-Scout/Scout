"""Why a scheduled run failed, and what to do about it: one classifier and one policy table (#937).

Before this module three classifiers read a failed run's log and could disagree: the retry wrapper's
bash pattern list (``templates/scripts/claude-with-retry.sh.tmpl``), the outcome recorder's
(``templates/scripts/run-outcome.sh.tmpl``) and each agent runtime's ``classify_failure``. Now both
shell scripts ask the engine (``scoutctl run-failure decide`` and ``scoutctl run-failure classify``), and
the Claude Code adapter's ``classify_failure`` is :func:`classify` too. A runtime that isn't Claude Code
keeps its own CLI's wording in its adapter; :func:`classify` maps that adapter's answer onto a cause.

Three layers, each testable on its own:

- :func:`classify` names the :class:`Cause` of one attempt's failure from its output and exit code.
  :func:`classify_run` does the same for a whole run log (the ledger's view: the last attempt decides,
  earlier attempts only when the last one says nothing). Every cause maps to the ``failure_class`` the
  run ledger has always carried (:data:`LEDGER_CLASS`), so health and the app read rows as before.
- :data:`POLICY` says, per cause, whether a run may start again from the top, whether it may be resumed,
  how it backs off, and whether the login is refreshed first.
- :func:`decide` applies that table to one failed attempt, given how many attempts are left, how many
  commits the run has made and whether it was resumed already.

A run that dies after its first commit is resumed, at most once (:data:`MAX_RESUMES`): the next attempt
gets the run's own prompt plus a note listing the commits it already made (:func:`resume_prompt`), and is
told not to redo them. It is never restarted from the top once it has commits, so no retry re-runs work
a commit already shows done. Claude Code's own ``--resume <session id>`` was the other option: the
session id is known (the transcript's file stem, ``scout.scripts.run_cost``), but resuming would need a
new path through ``agent-runtime exec`` and every adapter's launch line, and a crashed session's
transcript can end mid tool call; the note works for every runtime and the commits are the record of
what is done either way.

The patterns are POSIX EREs that Python's ``re`` reads the same way, matched with ``re.MULTILINE``: the
anchored ones are the CLI's own lines, so a session that merely quotes an error never matches them.
"""

from __future__ import annotations

import enum
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

CLAUDE_CODE = "claude-code"

# --- Patterns: Claude Code's own lines and the engine's banners ---------------------------------------

# "Claude rejected the login": the CLI's phrasing at the start of a line. scout.health re-exports it as
# CLI_AUTH_FAILURE_ERE for the doctor and the sign-in check.
AUTH_PATTERN = (
    "^(Failed to authenticate([.:]|$)"
    "|Invalid authentication credentials"
    "|API Error: 40[13]"
    "|OAuth (session|token)( has)? expired"
    "|Not logged in)"
)
# Cloudflare's bot-challenge page in front of the API. The CLI prints it as "Failed to authenticate. API
# Error: 403 …", but no credential was rejected: those lines are taken out before AUTH_PATTERN looks.
EDGE_CHALLENGE_PATTERN = r"API Error: 403 Attention Required! \| Cloudflare"
# What proves the login itself is bad: the API's own refusal (a 401/403 needs a working connection to arrive),
# its expired-token and bad-credentials words, or the CLI's local "Not logged in". A bare "Failed to
# authenticate." proves none of that: the CLI's sign-in step can fail because the request never got through.
AUTH_PROOF_PATTERN = (
    r"API Error: 40[13]|Invalid authentication credentials|OAuth (session|token)( has)? expired|^Not logged in"
)
# The sign-in race: the run started while another Claude Code process was refreshing the shared login's
# token. "yet" / "still": a real signed-out state is worded differently and stays AUTH_PATTERN's. `.{1,3}` is
# the apostrophe, straight or curly (three bytes in a byte-wise locale).
AUTH_RACE_PATTERN = (
    r"^(Error: )?(Claude Code )?couldn.{1,3}t verify your sign-in with Anthropic yet"
    r"|^(Error: )?Claude Code .{0,80}sign-in token was still being refreshed"
)
# Claude Code's managed-settings gate, the four "not loaded yet" endings a retry can fix (2026-12-01). Its
# other endings ("couldn't apply …", "doesn't allow Claude Code …") are not here: a retry can't fix them.
ORG_SETTINGS_PATTERN = (
    r"^(Error: )?Claude Code is still loading your organization.{1,3}s settings"
    r"|^(Error: )?Claude Code couldn.{1,3}t load your organization.{1,3}s settings"
    r"( \(timed out\)|: Anthropic (returned an error|asked it to retry shortly))"
    r"|^(Error: )?Claude Code couldn.{1,3}t reach Anthropic to load your organization.{1,3}s settings"
)
# `agent-runtime exec`'s banners: it stopped an attempt that started no session (exit 75), or stopped the
# run at its timeout (exit 124). Each counts only with its exit code, so a session quoting one doesn't.
START_TIMEOUT_PATTERN = r"^=== Scout session start timeout: "
START_TIMEOUT_EXIT = 75
RUN_TIMEOUT_PATTERN = r"^=== Scout run timeout: "
RUN_TIMEOUT_EXIT = 124
# The CLI's own words for losing its connection to the API: the errors a retry fixes.
API_CONNECTION_PATTERN = (
    r"socket connection was closed unexpectedly"
    r"|Unable to connect to API \((ECONNRESET|ConnectionRefused|ENOTFOUND|FailedToOpenSocket)\)"
    r"|Can.t reach the API server|Stream idle timeout|Connection closed mid-response|went to sleep mid-response"
)
# The API's 500, which the CLI itself calls temporary. The trailing space keeps "5000…" out.
API_SERVER_ERROR_PATTERN = r"^API Error: 500 "
OVERLOADED_PATTERN = r"529 Overloaded"
# Network error codes anywhere in the tail, matched case-insensitively. Looser than API_CONNECTION_PATTERN:
# a tool the session ran can print them too, so they name the ledger class but never restart a run.
NETWORK_HINT_PATTERN = (
    r"ENOTFOUND|ECONNRESET|ECONNREFUSED|ConnectionRefused|ETIMEDOUT|socket hang up"
    r"|socket connection was closed unexpectedly|Stream idle timeout|Connection closed mid-response"
    r"|FailedToOpenSocket"
)
GIT_LOCK_PATTERN = r"index\.lock|HEAD\.lock"
# Claude Code's quota message names its reset ("You've hit your session limit · resets 6:50pm"); keyed on the
# reset, not the wording, so "weekly limit" and "5-hour limit" match too. Case-insensitive.
USAGE_LIMIT_PATTERN = r"limit.{0,20}resets"
# Every other rate or usage limit, case-insensitively. A bare "429" is left out: it is inside numbers.
RATE_LIMIT_PATTERN = (
    r"rate.?limit|too many requests|API Error: 429|overloaded|usage limit|session limit|hit your .{0,20}limit"
)
# claude's own cap message, and the line `scoutctl budget record-attempt` writes when the wrapper withholds a
# retry because the run's budget is spent (#561). Case-insensitive.
BUDGET_PATTERN = r"Exceeded USD budget|budget spent.{0,8}no retry"
# The wrapper's banner before each attempt after the first; what follows the last one is the last attempt.
ATTEMPT_BANNER_PATTERN = r"^=== Claude retry attempt "

# A shell killed by signal N exits 128 + N: HUP, INT, KILL, TERM. Someone (the owner, launchd, the runner's
# own trap, #1076) ended the run, so it is never retried or resumed.
SIGNAL_EXITS = frozenset({128 + 1, 128 + 2, 128 + 9, 128 + 15})

_M = re.MULTILINE
_I = re.MULTILINE | re.IGNORECASE
_AUTH_RE = re.compile(AUTH_PATTERN, _M)
_AUTH_PROOF_RE = re.compile(AUTH_PROOF_PATTERN, _M)
_EDGE_RE = re.compile(EDGE_CHALLENGE_PATTERN, _M)
_AUTH_RACE_RE = re.compile(AUTH_RACE_PATTERN, _M)
_ORG_SETTINGS_RE = re.compile(ORG_SETTINGS_PATTERN, _M)
_START_TIMEOUT_RE = re.compile(START_TIMEOUT_PATTERN, _M)
_RUN_TIMEOUT_RE = re.compile(RUN_TIMEOUT_PATTERN, _M)
_API_CONNECTION_RE = re.compile(API_CONNECTION_PATTERN, _M)
_API_SERVER_ERROR_RE = re.compile(API_SERVER_ERROR_PATTERN, _M)
_OVERLOADED_RE = re.compile(OVERLOADED_PATTERN, _M)
_NETWORK_HINT_RE = re.compile(NETWORK_HINT_PATTERN, _I)
_GIT_LOCK_RE = re.compile(GIT_LOCK_PATTERN, _I)
_USAGE_LIMIT_RE = re.compile(USAGE_LIMIT_PATTERN, _I)
_RATE_LIMIT_RE = re.compile(RATE_LIMIT_PATTERN, _I)
_BUDGET_RE = re.compile(BUDGET_PATTERN, _I)
_ATTEMPT_BANNER_RE = re.compile(ATTEMPT_BANNER_PATTERN, _M)

DETAIL_MAX = 200


class Cause(enum.StrEnum):
    """Why one attempt failed. Finer than the ledger's ``failure_class``: the policy needs the difference
    between the CLI losing its own connection (retried) and a tool printing ECONNRESET (not)."""

    OK = "ok"
    RUN_TIMEOUT = "run_timeout"  # exec stopped the run at its timeout (exit 124 and its banner)
    SIGNALLED = "signalled"  # the attempt was killed by HUP, INT, KILL or TERM
    BUDGET = "budget"  # the run's cap or the window's budget is spent
    AUTH_REJECTED = "auth_rejected"  # Claude rejected the login or token
    # "Failed to authenticate" with no proof the login is bad, while the CLI was losing its connection
    AUTH_UNCONFIRMED = "auth_unconfirmed"
    AUTH_RACE = "auth_race"  # another process was refreshing the shared login
    ORG_SETTINGS = "org_settings"  # the organization's managed settings weren't loaded yet
    START_TIMEOUT = "start_timeout"  # exec stopped an attempt that started no session (exit 75 and its banner)
    EDGE_CHALLENGE = "edge_challenge"  # Cloudflare's challenge page in front of the API
    NETWORK = "network"  # the CLI lost its connection to the API
    API_SERVER_ERROR = "api_server_error"  # the API's 500
    OVERLOADED = "overloaded"  # the API's 529
    NETWORK_HINT = "network_hint"  # a network error code in the output, not in the CLI's own words
    GIT_LOCK = "git_lock"  # a stale .git lock blocked a commit
    USAGE_LIMIT = "usage_limit"  # Claude's quota, with the reset it names
    RATE_LIMIT = "rate_limit"  # any other rate or usage limit
    CRASH = "crash"  # a non-zero exit nothing above explains


# The run ledger's failure_class for each cause: the values run-outcome.sh has always written, so health,
# `scoutctl runs --json` and the app read rows as before.
LEDGER_CLASS: dict[Cause, str] = {
    Cause.OK: "ok",
    Cause.RUN_TIMEOUT: "timeout",
    Cause.SIGNALLED: "unknown",
    Cause.BUDGET: "budget",
    Cause.AUTH_REJECTED: "oauth_expired",
    Cause.AUTH_UNCONFIRMED: "oauth_expired",
    Cause.AUTH_RACE: "auth_race",
    Cause.ORG_SETTINGS: "org_settings",
    Cause.START_TIMEOUT: "start_timeout",
    Cause.EDGE_CHALLENGE: "network",
    Cause.NETWORK: "network",
    Cause.API_SERVER_ERROR: "unknown",
    Cause.OVERLOADED: "rate_limited",
    Cause.NETWORK_HINT: "network",
    Cause.GIT_LOCK: "git_lock",
    Cause.USAGE_LIMIT: "rate_limited",
    Cause.RATE_LIMIT: "rate_limited",
    Cause.CRASH: "unknown",
}


class Backoff(enum.StrEnum):
    NONE = "none"  # no retry follows
    LINEAR = "linear"  # the wrapper's SCOUT_RETRY_BACKOFF_S × attempt, then the next attempt
    # No retry in this run: the limit lifts hours later. rate-limit-detect.sh records its reset (budget
    # resets-at) and the budget gate holds later slots until then (#407).
    UNTIL_RESET = "until_reset"


@dataclass(frozen=True)
class Policy:
    """What a failure of one cause allows.

    ``restart``: the run may start again from the top, while it has no commits. ``resume``: a run with
    commits may continue from them, once. ``refresh_login``: refresh the login (outside the sandbox) before
    the next attempt. ``why``: said in the log when no retry follows.
    """

    restart: bool
    resume: bool
    backoff: Backoff
    why: str
    refresh_login: bool = False


_STOP = Backoff.NONE
_LINEAR = Backoff.LINEAR

# The policy, one row per cause. tests/unit/test_run_failure.py walks it.
POLICY: dict[Cause, Policy] = {
    Cause.OK: Policy(False, False, _STOP, "the run succeeded"),
    Cause.RUN_TIMEOUT: Policy(False, False, _STOP, "the run reached its timeout"),
    Cause.SIGNALLED: Policy(False, False, _STOP, "the attempt was stopped by a signal"),
    Cause.BUDGET: Policy(False, False, _STOP, "the run's budget is spent"),
    Cause.AUTH_REJECTED: Policy(False, False, _STOP, "Claude rejected the login: it needs signing in again"),
    # Bounded like any transient cause; the login is refreshed first, so a real sign-out shows as one again.
    Cause.AUTH_UNCONFIRMED: Policy(
        True, True, _LINEAR, "the sign-in kept failing while the connection was failing", refresh_login=True
    ),
    Cause.AUTH_RACE: Policy(True, True, _LINEAR, "the sign-in race persisted", refresh_login=True),
    Cause.ORG_SETTINGS: Policy(True, True, _LINEAR, "the organization's settings never loaded"),
    Cause.START_TIMEOUT: Policy(True, True, _LINEAR, "no session started"),
    Cause.EDGE_CHALLENGE: Policy(True, True, _LINEAR, "the API's edge kept refusing the request"),
    Cause.NETWORK: Policy(True, True, _LINEAR, "the connection to the API kept failing"),
    Cause.API_SERVER_ERROR: Policy(True, True, _LINEAR, "the API kept returning server errors"),
    Cause.OVERLOADED: Policy(True, True, _LINEAR, "the API stayed overloaded"),
    # Not the CLI's own words, so not proof the run can't go on: never restarted, but resumed with commits.
    Cause.NETWORK_HINT: Policy(False, True, _STOP, "a network error the CLI didn't report as its own"),
    Cause.GIT_LOCK: Policy(False, False, _STOP, "a stale .git lock blocks commits"),
    Cause.USAGE_LIMIT: Policy(
        False, False, Backoff.UNTIL_RESET, "Claude's usage limit: later slots wait for its reset"
    ),
    Cause.RATE_LIMIT: Policy(False, False, Backoff.UNTIL_RESET, "a rate limit: later slots back off"),
    Cause.CRASH: Policy(False, True, _STOP, "the failure is not one a retry fixes"),
}

MAX_RESUMES = 1  # a run is resumed at most once


@dataclass(frozen=True)
class Classification:
    cause: Cause
    detail: str  # the line that decided it (at most DETAIL_MAX characters), or "exit N"
    resets_at: datetime | None = None  # a usage limit's reset, when the line names one

    @property
    def failure_class(self) -> str:
        return LEDGER_CLASS[self.cause]

    @property
    def policy(self) -> Policy:
        return POLICY[self.cause]


def _line(m: re.Match[str]) -> str:
    """The whole line a match is on, trimmed to DETAIL_MAX."""
    text = m.string
    start = text.rfind("\n", 0, m.start()) + 1
    end = text.find("\n", m.end())
    return text[start : end if end >= 0 else len(text)].strip()[:DETAIL_MAX]


def _found(cause: Cause, m: re.Match[str]) -> Classification:
    return Classification(cause, _line(m))


def _usage_limit(text: str, now: datetime | None) -> Classification | None:
    lines = [line for line in text.splitlines() if _USAGE_LIMIT_RE.search(line)]
    if not lines:
        return None
    from scout.scripts.rate_limit_reset import find_reset

    line = lines[-1]
    when = find_reset(line, now=now or datetime.now(UTC).astimezone())
    return Classification(Cause.USAGE_LIMIT, line.strip()[:DETAIL_MAX], when)


def _engine_banners(text: str, exit_code: int) -> Classification | None:
    """What any runtime's attempt can end on: exit 0, exec's banners with their exit codes, a signal, the budget."""
    if exit_code == 0:
        return Classification(Cause.OK, "exit 0")
    if exit_code == RUN_TIMEOUT_EXIT and (m := _RUN_TIMEOUT_RE.search(text)):
        return _found(Cause.RUN_TIMEOUT, m)
    if exit_code in SIGNAL_EXITS:
        return Classification(Cause.SIGNALLED, f"exit {exit_code}")
    if m := _BUDGET_RE.search(text):
        return _found(Cause.BUDGET, m)
    return None


def _claude_code(text: str, exit_code: int, now: datetime | None) -> Classification:
    # The challenge line also starts "Failed to authenticate.", so it is taken out before AUTH looks: a real
    # 401/403 beside it is still a rejected login.
    auth_text = "\n".join(line for line in text.splitlines() if not _EDGE_RE.search(line))
    if m := _AUTH_RE.search(auth_text):
        # A network blip during sign-in can print "Failed to authenticate." beside the CLI's own connection
        # error. Without the API's refusal or the local "Not logged in" that is not proof of a bad login, so
        # it gets the bounded transient retry instead of a stop (#937 review).
        if not _AUTH_PROOF_RE.search(auth_text) and (net := _API_CONNECTION_RE.search(text)):
            return Classification(Cause.AUTH_UNCONFIRMED, f"{m.group(0).strip()} ({net.group(0)})"[:DETAIL_MAX])
        return _found(Cause.AUTH_REJECTED, m)
    if m := _AUTH_RACE_RE.search(text):
        return _found(Cause.AUTH_RACE, m)
    if m := _ORG_SETTINGS_RE.search(text):
        return _found(Cause.ORG_SETTINGS, m)
    if exit_code == START_TIMEOUT_EXIT and (m := _START_TIMEOUT_RE.search(text)):
        return _found(Cause.START_TIMEOUT, m)
    for cause, regex in (
        (Cause.EDGE_CHALLENGE, _EDGE_RE),
        (Cause.NETWORK, _API_CONNECTION_RE),
        (Cause.API_SERVER_ERROR, _API_SERVER_ERROR_RE),
        (Cause.OVERLOADED, _OVERLOADED_RE),
        (Cause.NETWORK_HINT, _NETWORK_HINT_RE),
        (Cause.GIT_LOCK, _GIT_LOCK_RE),
    ):
        if m := regex.search(text):
            return _found(cause, m)
    if limit := _usage_limit(text, now):
        return limit
    if m := _RATE_LIMIT_RE.search(text):
        return _found(Cause.RATE_LIMIT, m)
    return Classification(Cause.CRASH, f"exit {exit_code}")


def _other_runtime(text: str, exit_code: int, runtime: str) -> Classification:
    """A runtime that isn't Claude Code: its adapter knows its CLI's words; its kind maps onto a cause."""
    from scout.agent_runtimes import registry
    from scout.agent_runtimes.base import FailureKind

    if m := _GIT_LOCK_RE.search(text):
        return _found(Cause.GIT_LOCK, m)
    if exit_code == START_TIMEOUT_EXIT and (m := _START_TIMEOUT_RE.search(text)):
        return _found(Cause.START_TIMEOUT, m)
    failure = registry.get(runtime).classify_failure(text, exit_code)
    cause = {
        FailureKind.TRANSIENT: Cause.NETWORK,
        FailureKind.AUTH: Cause.AUTH_REJECTED,
        FailureKind.USAGE_LIMIT: Cause.USAGE_LIMIT,
        FailureKind.BUDGET: Cause.BUDGET,
    }.get(failure.kind, Cause.CRASH)
    return Classification(cause, failure.detail[:DETAIL_MAX], failure.resets_at)


def classify(text: str, exit_code: int, *, runtime: str = CLAUDE_CODE, now: datetime | None = None) -> Classification:
    """The cause of one attempt's failure, from that attempt's output only.

    The order matters where two causes can show in one attempt: a spent budget or a rejected login ends the
    run whatever else it printed, and the CLI's own connection errors are judged before the looser hints.
    A runtime that isn't Claude Code is classified by its adapter (an unknown runtime raises ``KeyError``).
    """
    if banner := _engine_banners(text, exit_code):
        return banner
    if runtime != CLAUDE_CODE:
        return _other_runtime(text, exit_code, runtime)
    return _claude_code(text, exit_code, now)


def last_attempt(log_text: str) -> str:
    """What follows the wrapper's last ``=== Claude retry attempt`` banner: the last attempt's output."""
    starts = [m.end() for m in _ATTEMPT_BANNER_RE.finditer(log_text)]
    if not starts:
        return log_text
    nl = log_text.find("\n", starts[-1])
    return log_text[nl + 1 :] if nl >= 0 else ""


def classify_run(
    log_text: str, exit_code: int, *, runtime: str = CLAUDE_CODE, now: datetime | None = None
) -> Classification:
    """The run ledger's view of a whole run log's tail: the last attempt decides; when it says nothing
    (``crash``), the earlier attempts are read too, so a retry that died without a word after a dropped
    connection is still a network failure."""
    last = classify(last_attempt(log_text), exit_code, runtime=runtime, now=now)
    if last.cause is not Cause.CRASH:
        return last
    whole = classify(log_text, exit_code, runtime=runtime, now=now)
    return whole if whole.cause is not Cause.CRASH else last


# --- The decision -------------------------------------------------------------------------------------


class Action(enum.StrEnum):
    RETRY = "retry"  # start the run again from the top
    RESUME = "resume"  # continue the run from its commits
    STOP = "stop"  # no further attempt


@dataclass(frozen=True)
class Decision:
    action: Action
    # retry | resume | exhausted | not_retryable | resumed_once | retries_off | resume_off; plus the cause
    # itself for auth_rejected, usage_limit and rate_limit, which the wrapper words on their own.
    reason: str
    why: str

    @property
    def stops(self) -> bool:
        return self.action is Action.STOP


def decide(
    c: Classification,
    *,
    attempt: int,
    max_attempts: int,
    commits: int | None,
    resumed: int = 0,
    resume_allowed: bool = True,
) -> Decision:
    """What follows failed attempt ``attempt`` of ``max_attempts``.

    ``commits``: the commits in the run's window so far, or None when they couldn't be counted. A run with
    commits is never started again from the top: that would redo them. It is resumed instead, when its
    cause allows it, retries are on (``max_attempts`` > 1, ``resume_allowed``) and it wasn't resumed already;
    the one resume may take the run one attempt past ``max_attempts``. A run with no commits (or none that
    could be counted) is never resumed: there is nothing to continue from.
    """
    policy = POLICY[c.cause]
    if c.cause in (Cause.AUTH_REJECTED, Cause.USAGE_LIMIT, Cause.RATE_LIMIT):
        return Decision(Action.STOP, str(c.cause), policy.why)
    if commits and policy.resume:
        if max_attempts <= 1:
            return Decision(Action.STOP, "retries_off", "retries are off (SCOUT_RETRY_MAX=1 or SCOUT_RETRY_DISABLE=1)")
        if not resume_allowed:
            return Decision(Action.STOP, "resume_off", "resuming is off (SCOUT_RETRY_RESUME=0)")
        if resumed >= MAX_RESUMES:
            return Decision(Action.STOP, "resumed_once", "the run was resumed once already")
        return Decision(Action.RESUME, "resume", f"{commits} commit(s) made before the failure")
    if attempt >= max_attempts:
        return Decision(Action.STOP, "exhausted", policy.why)
    if commits and policy.restart:  # unreachable while every restartable cause is resumable; kept as the rule
        return Decision(Action.STOP, "not_retryable", "starting again would redo the run's commits")
    if not policy.restart:
        return Decision(Action.STOP, "not_retryable", policy.why)
    return Decision(Action.RETRY, "retry", f"{c.cause} is transient")


# --- Commits and the resume prompt ----------------------------------------------------------------------

MAX_LISTED_COMMITS = 30
_GIT_TIMEOUT_S = 20


def _plausible_start(started: int, until: int) -> bool:
    # git's approxidate never errors: an unparseable or tiny --since silently means "now" (run-outcome.sh's
    # measure_commits checks the same bound for the same reason, #237).
    return 1_000_000_000 < started <= until


def commits_since(vault: Path, started: int, *, until: int | None = None) -> list[tuple[str, str]] | None:
    """The commits in ``vault`` between ``started`` and ``until`` (epoch seconds), newest first, as
    (short sha, subject); None when they can't be measured (no git, no repo, an implausible start)."""
    end = until if until is not None else int(datetime.now(UTC).timestamp())
    if not _plausible_start(started, end):
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(vault), "log", f"--since=@{started}", f"--until=@{end}", "--format=%h%x09%s"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    rows: list[tuple[str, str]] = []
    for line in out.stdout.splitlines():
        sha, _, subject = line.partition("\t")
        if sha:
            rows.append((sha, subject.strip()))
    return rows


def resume_prompt(prompt: str, commits: Sequence[tuple[str, str]], cause: Cause | str) -> str:
    """The run's own prompt, then a note: an earlier attempt stopped after these commits; don't redo them.

    Appended, never prepended: a runner's prompt may open with a command the CLI reads first.
    """
    listed = [f"- {sha} {subject}"[:200] for sha, subject in commits[:MAX_LISTED_COMMITS]]
    if len(commits) > MAX_LISTED_COMMITS:
        listed.append(f"- … and {len(commits) - MAX_LISTED_COMMITS} older commit(s)")
    return (
        f"{prompt.rstrip()}\n\n"
        "---\n"
        "RESUMING THIS RUN. An earlier attempt of this same run stopped before it finished "
        f"(cause: {cause}) after it had already made these commits:\n"
        + "\n".join(listed)
        + "\n\nThat work is done. Do not redo, revert or re-commit it. Read those commits first "
        "(`git show --stat <sha>`) to see how far the run got, then carry on with only what is left. "
        "If they show the run's work is already complete, finish the run's usual wrap-up without new "
        "commits, and do not send a message the earlier attempt already sent.\n"
    )


# --- What the shell scripts read --------------------------------------------------------------------------

ATTEMPT_TAIL_LINES = 50  # the retry wrapper judges an attempt by its last 50 lines
RUN_TAIL_BYTES = 20_000  # the outcome recorder judges a run by its log's last 20 000 bytes
RETRY_STEP = "retry"  # the run-events.jsonl step each decision is recorded as


def read_attempt(log: Path, from_byte: int = 0) -> str | None:
    """The last ATTEMPT_TAIL_LINES lines the log gained from ``from_byte`` on (the attempt's own output: the
    log also holds the pre-session hooks' output and every earlier attempt); None when it can't be read."""
    try:
        with log.open("rb") as fh:
            fh.seek(max(0, from_byte))
            data = fh.read()
    except OSError:
        return None
    lines = data.decode("utf-8", errors="replace").splitlines()
    return "\n".join(lines[-ATTEMPT_TAIL_LINES:])


def read_run_tail(log: Path) -> str | None:
    """The log's last RUN_TAIL_BYTES bytes; None when it can't be read."""
    try:
        with log.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - RUN_TAIL_BYTES))
            data = fh.read()
    except OSError:
        return None
    return data.decode("utf-8", errors="replace")


def _shell_value(value: object) -> str:
    """One line, so ``KEY=VALUE`` output parses with ``read``."""
    return " ".join(str(value).split())


def decision_lines(c: Classification, d: Decision, *, commits: int | None) -> list[str]:
    """``scoutctl run-failure decide``'s output, one ``key=value`` per line, for the retry wrapper."""
    resets = c.resets_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if c.resets_at else ""
    fields = {
        "action": d.action,
        "reason": d.reason,
        "cause": c.cause,
        "failure_class": c.failure_class,
        "backoff": c.policy.backoff if d.action is not Action.STOP else Backoff.NONE,
        "refresh_login": "1" if c.policy.refresh_login and d.action is not Action.STOP else "0",
        "commits": "" if commits is None else commits,
        "resets_at": resets,
        "why": d.why,
        "detail": c.detail,
    }
    return [f"{k}={_shell_value(v)}" for k, v in fields.items()]


def record_decision(vault: Path | None, c: Classification, d: Decision, *, attempt: int, commits: int | None) -> bool:
    """A start and an end row of step ``retry`` in run-events.jsonl (#941), carrying the decision, so a
    run's events say each failed attempt's cause and whether it was retried, resumed or stopped."""
    from scout import run_steps

    now = run_steps.now_ms()
    tags = {
        "attempt": attempt,
        "action": str(d.action),
        "reason": d.reason,
        "cause": str(c.cause),
        "failure_class": c.failure_class,
        "commits": commits,
    }
    started = run_steps.emit(vault, run_steps.EVENT_START, RETRY_STEP, now, **tags)
    ended = run_steps.emit(vault, run_steps.EVENT_END, RETRY_STEP, now, status="ok", duration_ms=0, **tags)
    return started and ended


__all__ = [
    "API_CONNECTION_PATTERN",
    "API_SERVER_ERROR_PATTERN",
    "ATTEMPT_BANNER_PATTERN",
    "AUTH_PATTERN",
    "AUTH_PROOF_PATTERN",
    "AUTH_RACE_PATTERN",
    "BUDGET_PATTERN",
    "CLAUDE_CODE",
    "EDGE_CHALLENGE_PATTERN",
    "GIT_LOCK_PATTERN",
    "LEDGER_CLASS",
    "MAX_RESUMES",
    "NETWORK_HINT_PATTERN",
    "ORG_SETTINGS_PATTERN",
    "OVERLOADED_PATTERN",
    "POLICY",
    "RATE_LIMIT_PATTERN",
    "RUN_TIMEOUT_EXIT",
    "RUN_TIMEOUT_PATTERN",
    "SIGNAL_EXITS",
    "START_TIMEOUT_EXIT",
    "START_TIMEOUT_PATTERN",
    "USAGE_LIMIT_PATTERN",
    "Action",
    "Backoff",
    "Cause",
    "Classification",
    "Decision",
    "Policy",
    "ATTEMPT_TAIL_LINES",
    "RETRY_STEP",
    "RUN_TAIL_BYTES",
    "classify",
    "classify_run",
    "commits_since",
    "decide",
    "decision_lines",
    "last_attempt",
    "read_attempt",
    "read_run_tail",
    "record_decision",
    "resume_prompt",
]
