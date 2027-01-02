"""Why a scheduled run's attempt failed, and whether running it again can help (#937).

One definition, in place of the regex lists the retry wrapper (``claude-with-retry.sh``), the outcome recorder
(``run-outcome.sh``) and the Claude Code adapter each kept: they disagreed, so a run could be retried as a dropped
connection and recorded as ``unknown``, or recorded as ``network`` and never retried.

Who asks:

- the wrapper, after each failed attempt and outside the write sandbox: ``scoutctl run-failure judge`` with the
  attempt's own part of the run log (:func:`judge_attempt`). It retries only when the answer says so;
- the recorder, at the end of the run: ``scoutctl run-failure class`` (:func:`recorded_or_judged`), the wrapper's
  verdict on the last attempt when there is one, else the same judgement of the log;
- :class:`scout.agent_runtimes.claude_code.ClaudeCode`, whose ``classify_failure`` maps :func:`judge`'s answer.

What the judgement rests on:

- **the CLI's own output and its exit code.** ``claude -p`` prints the session's last message and its own errors on
  the same stream, so a message that quotes an error could pass for one. :func:`own_lines` takes the last message
  the model wrote (from the session's transcript; Claude Code marks its own error rows there) out of the attempt's
  output before anything is matched;
- **one attempt.** The pre-session hooks and earlier attempts are in the same log and say nothing about this one.

The wrapper's verdict reaches the recorder through an owner store (:func:`store_path`), which a run can't write: a
file in the vault, whatever it says, is never read. The wrapper writes it after the session has exited. So the verdict
is made and kept outside the run; what it is made from, the attempt's output, is still something the run prints.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout import safe_write

# Claude Code's sign-in race: another of its processes was refreshing the shared login's token as this one started, or
# the login's access token was due inside the write sandbox, where it can't be refreshed. Anchored to the line start;
# both say "yet" / "still", and a signed-out state words itself differently (see scout.health.CLI_AUTH_FAILURE_ERE).
# ``.{1,3}`` is the apostrophe, straight or curly.
AUTH_RACE_PATTERN = (
    r"^(Error: )?(Claude Code )?couldn.{1,3}t verify your sign-in with Anthropic yet"
    r"|^(Error: )?Claude Code .{0,80}sign-in token was still being refreshed"
)
# The login's access token ended while a run held it (#893). It lasts hours and Claude Code renews it, but not in the
# write sandbox, so the login itself is usually fine: a refresh outside the sandbox tells. A login that has ended is
# worded otherwise ("OAuth session expired", "Not logged in", "Invalid authentication credentials").
LOGIN_EXPIRED_PATTERN = r"^(Failed to authenticate\. )?(API Error: 401 )?OAuth (access )?token has expired"
# Its managed-settings gate: the account's organization publishes settings and they hadn't loaded, so no session began.
# Only the endings Claude Code itself follows with "Try again". Left out, because a retry can't fix them: "the reply
# came from a network proxy", "couldn't apply your organization's managed settings", "doesn't allow Claude Code for
# this account", "because of an internal error", "does not load your organization's settings in the mode …".
ORG_SETTINGS_PATTERN = (
    r"^(Error: )?Claude Code is still loading your organization.{1,3}s settings"
    r"|^(Error: )?Claude Code couldn.{1,3}t load your organization.{1,3}s settings"
    r"( \(timed out\)|: Anthropic (returned an error|asked it to retry shortly))"
    r"|^(Error: )?Claude Code couldn.{1,3}t reach Anthropic to load your organization.{1,3}s settings"
)
# Cloudflare's bot-challenge page in front of the API. Claude Code prints it as "Failed to authenticate. API Error: 403
# Attention Required! | Cloudflare", but no credential was rejected: the edge refused the request.
EDGE_CHALLENGE_PATTERN = r"API Error: 403 Attention Required! \| Cloudflare"
# `scoutctl agent-runtime exec`'s banners (scout/agent_runtimes/exec.py), each meaning something only with its exit
# code: it stopped an attempt that started no session, or the run at its timeout.
START_TIMEOUT_PATTERN = r"^=== Scout session start timeout: "
START_TIMEOUT_EXIT = 75
RUN_TIMEOUT_PATTERN = r"^=== Scout run timeout: "
RUN_TIMEOUT_EXIT = 124
# claude's cap message, or the line `scoutctl budget record-attempt` writes when the run's money is spent (#561).
BUDGET_PATTERN = r"^(Error: )?Exceeded USD budget|^(=== )?budget spent.{0,8}no retry"
# The limits on the account or the API that Claude Code reports, each as it opens one of its own lines (2.1.357, and
# older wordings): a line that only mentions a limit, a 429 or a capacity is somebody else's (a connector, a note, a
# hook) and pauses nothing. Not here, because waiting can't help: a request, prompt or context that is too large, and
# a model the plan needs usage credits for. rate-limit-detect.sh falls back on the same string when the engine can't
# answer (a test keeps them equal), so it is written in what Python and `grep -E` share: ASCII, no \d, \b or (?:.
LIMIT_PATTERN = (
    r"^(API Error: |Error: )?("
    r"You(.{1,3}ve| have) (hit|reached) your .{0,60}(limit|budget)"
    r"|You.{1,3}re (now )?out of (extra usage|usage credits)|Your organization is out of usage credits"
    r"|The organization you.{1,3}re using is out of usage credits"
    r"|Usage credits ran out|Credit balance (is )?too low"
    r"|(Claude (AI )?)?usage limit reached"
    r"|((Claude|AI|Opus|Sonnet|Haiku|Fable|[0-9]+-hour|weekly|daily|monthly|session|spend|usage) ){0,3}"
    r"limit reached.{1,6}resets"
    r"|Usage is paused for your organization|This request exceeds your .{1,20} budget"
    r"|Server is temporarily limiting requests|Request rejected \(429\)"
    r"|(Claude|Opus|Sonnet|Haiku|Fable)[A-Za-z0-9. ]{0,20} is experiencing high load)"
    r"|^(API )?Error: (Repeated )?(429|529)([^0-9]|$)"
    r"|^API Error: .{0,80}(overloaded|too many requests|rate.?limit|throttl|at capacity)"
    r"|^API Error: .{0,120}(reached your specified .{0,20}usage limits|credit balance is too low)"
)
# One of those lines that names its own reset ("You've hit your weekly limit · resets Oct 13 at 2pm"). It lifts hours
# later: a backoff of seconds would retry into the same limit.
USAGE_LIMIT_PATTERN = (
    r"^(API Error: |Error: )?("
    r"You(.{1,3}ve| have) (hit|reached) your .{0,60}(limit|budget)"
    r"|You.{1,3}re (now )?out of (extra usage|usage credits)"
    r"|((Claude|AI|Opus|Sonnet|Haiku|Fable|[0-9]+-hour|weekly|daily|monthly|session|spend|usage) ){0,3}limit reached"
    r").{1,20}resets"
)
OVERLOADED_PATTERN = r"529 Overloaded"
# What a fresh attempt can get past: a dropped or refused connection, a name that didn't resolve, a host that slept,
# the API's own "usually temporary" 500 (the trailing space keeps "5000…" out). `.` in Can.t is the apostrophe.
NETWORK_RETRY_PATTERN = (
    r"socket connection was closed unexpectedly"
    r"|Unable to connect to API \((?:ECONNRESET|ConnectionRefused|ENOTFOUND|FailedToOpenSocket)\)"
    r"|Can.t reach the API server|Stream idle timeout|Connection closed mid-response|went to sleep mid-response"
    r"|^API Error: 500 "
    r"|^(API )?Error: .{0,200}(\bETIMEDOUT\b|socket hang up)"
)
# Named for the ledger only, never retried on: words that say what kind of failure it was, in any own line.
NETWORK_SEEN_PATTERN = (
    r"ENOTFOUND|ECONNRESET|ECONNREFUSED|ConnectionRefused|ETIMEDOUT|socket hang up|FailedToOpenSocket"
    r"|socket connection was closed unexpectedly|Stream idle timeout|Connection closed mid-response"
)
GIT_LOCK_PATTERN = r"index\.lock|HEAD\.lock|refs/heads/\S+\.lock"
# What no further session can get past, the CLI's own words: the turn cap, a prompt over the model's window, a model
# that doesn't exist or isn't open to the account (an account out of credit is a limit: LIMIT_PATTERN). Named only
# (``unknown``, no retry, as before), so that a run with commits isn't resumed into it (scout.run_resume).
PERMANENT_PATTERN = (
    r"Reached max turns|prompt is too long|issue with the selected model"
    r"|not_found_error.{0,80}\bmodel\b"
)
# The Claude account or its organization may not use Claude Code, in the CLI's own words (see
# code.claude.com/docs/en/errors).
# No retry helps, and signing in again with the same account usually doesn't either. "does not have access" is also how
# versions before 2.1.287 worded a revoked login, so the owner is told to sign in again first.
NO_ACCESS_PATTERN = (
    r"^(API Error: |Error: )?Your (account|organization) does not have access to Claude"
    r"|^(API Error: |Error: )?Your organization has disabled Claude subscription access"
    r"|^Your account is on hold and can.{1,3}t (use|sign in to) Claude Code"
)
# Another runtime's CLI words its limits its own way. Its adapter names the ones it knows; this only labels the rest.
OTHER_RATE_LIMIT_PATTERN = (
    r"rate.?limit|too many requests|API Error: 429|overloaded|usage limit|session limit|hit your .{0,20}limit"
)


@dataclass(frozen=True)
class Verdict:
    """``failure_class`` is the ledger's name for it (``run-outcomes.jsonl``); ``why`` a short code for the wrapper's
    messages; ``line`` the CLI's line it rests on, never anything the model wrote."""

    failure_class: str
    retry: bool
    why: str
    line: str | None = None


@dataclass(frozen=True)
class Rule:
    failure_class: str
    retry: bool
    why: str
    pattern: str
    exit_code: int | None = None  # the exit code it needs, or None: any
    ignore_case: bool = False
    unless: str | None = None  # a line this matches isn't the rule's, whatever else it says

    def find(self, lines: Sequence[str], exit_code: int) -> str | None:
        """The last line that matches, or None."""
        if self.exit_code is not None and exit_code != self.exit_code:
            return None
        rx = re.compile(self.pattern, re.IGNORECASE if self.ignore_case else 0)
        not_rx = re.compile(self.unless) if self.unless else None
        return next((ln for ln in reversed(lines) if rx.search(ln) and not (not_rx and not_rx.search(ln))), None)


def rejected_login_rule(*, any_403: bool = True) -> Rule:
    """The one rule for "Claude rejected the login", for a run's attempt and for the refresh outside the sandbox.

    Cloudflare's challenge line also opens "Failed to authenticate.", but says nothing about the login. For the refresh
    (``any_403=False``) no 403 does: a refused request isn't a login that ended, and "rejected" there ends the run."""
    from scout.health import CLI_AUTH_FAILURE_ERE

    unless = EDGE_CHALLENGE_PATTERN if any_403 else r"\b403\b"
    return Rule("oauth_expired", False, "login_rejected", CLI_AUTH_FAILURE_ERE, unless=unless)


def claude_rules() -> tuple[Rule, ...]:
    """Claude Code's failures, first match wins. What a retry can't help comes before what it can, so a rejected
    login or a spent limit in the attempt beats a dropped connection beside it."""
    return (
        # The ledger's class stays oauth_expired: when no renewal helps, the owner has to sign in.
        Rule("oauth_expired", True, "login_expired", LOGIN_EXPIRED_PATTERN),
        rejected_login_rule(),
        Rule("no_access", False, "permanent", NO_ACCESS_PATTERN),
        Rule("timeout", False, "timeout", RUN_TIMEOUT_PATTERN, exit_code=RUN_TIMEOUT_EXIT),
        Rule("budget", False, "budget", BUDGET_PATTERN, ignore_case=True),
        Rule("rate_limited", False, "usage_limit", USAGE_LIMIT_PATTERN, ignore_case=True, unless=NETWORK_RETRY_PATTERN),
        Rule("auth_race", True, "auth_race", AUTH_RACE_PATTERN),
        Rule("org_settings", True, "org_settings", ORG_SETTINGS_PATTERN),
        Rule("start_timeout", True, "start_timeout", START_TIMEOUT_PATTERN, exit_code=START_TIMEOUT_EXIT),
        Rule("network", True, "edge_challenge", EDGE_CHALLENGE_PATTERN),
        Rule("rate_limited", True, "overloaded", OVERLOADED_PATTERN),
        Rule("network", True, "network", NETWORK_RETRY_PATTERN),
        _LIMIT_RULE,
        *_NAMED_ONLY,
        _PERMANENT_RULE,
    )


_NAMED_ONLY = (
    Rule("network", False, "not_retryable", NETWORK_SEEN_PATTERN, ignore_case=True),
    Rule("git_lock", False, "not_retryable", GIT_LOCK_PATTERN, ignore_case=True),
)
# Before the two above: it opens one of the CLI's own lines, and they are words in any line.
_LIMIT_RULE = Rule(
    "rate_limited", False, "not_retryable", LIMIT_PATTERN, ignore_case=True, unless=NETWORK_RETRY_PATTERN
)
# Last in every list: it names only what nothing before it does, so no verdict moves.
_PERMANENT_RULE = Rule("unknown", False, "permanent", PERMANENT_PATTERN, ignore_case=True)
_OTHER_NAMED_ONLY = (
    *_NAMED_ONLY,
    Rule("rate_limited", False, "not_retryable", OTHER_RATE_LIMIT_PATTERN, ignore_case=True),
    _PERMANENT_RULE,
)
_UNKNOWN = Verdict("unknown", False, "not_retryable")
# The engine didn't answer when the attempt failed, so it was neither named nor retried. run-outcome.sh writes the same
# class when the engine can't answer it either.
ENGINE_UNREACHABLE = "engine_unreachable"


def _first(rules: Iterable[Rule], lines: Sequence[str], exit_code: int) -> Verdict | None:
    for rule in rules:
        line = rule.find(lines, exit_code)
        if line is not None:
            return Verdict(rule.failure_class, rule.retry, rule.why, line.strip()[:300])
    return None


def _judge_other_runtime(runtime: str, lines: Sequence[str], exit_code: int) -> Verdict:
    """A run of another agent CLI, by its adapter's own rules. Its sign-in trouble is ``unknown`` in the ledger:
    ``oauth_expired`` tells the owner to sign in to Claude."""
    from scout.agent_runtimes import registry
    from scout.agent_runtimes.base import FailureKind

    # Scout's own banners and the cap, whatever the runtime; and Claude's rejected-login line, which alerts today
    # whichever runtime the run was on.
    scouts = [r for r in claude_rules() if r.why in ("login_rejected", "timeout", "budget", "start_timeout")]
    if found := _first(scouts, lines, exit_code):
        return found
    try:
        failure = registry.get(runtime).classify_failure("\n".join(lines), exit_code)
    except KeyError:
        return _UNKNOWN
    if failure.kind is FailureKind.USAGE_LIMIT:
        return Verdict("rate_limited", False, "usage_limit", (failure.detail or "")[:300] or None)
    if failure.kind is FailureKind.TRANSIENT:
        return Verdict("network", True, "network", (failure.detail or "")[:300] or None)
    if failure.kind is FailureKind.AUTH:
        # Still unknown and not retried; the why says the CLI couldn't sign in, so that it isn't resumed either.
        return Verdict("unknown", False, "runtime_login", (failure.detail or "")[:300] or None)
    # Not its stream-json events (lines that open with "{"): they carry the model's text.
    return _first(_OTHER_NAMED_ONLY, [ln for ln in lines if not ln.lstrip().startswith("{")], exit_code) or _UNKNOWN


# The only classes a run on a local model keeps: Scout's own stops and caps, and a git lock.
_LOCAL_CLASSES = frozenset({"timeout", "budget", "start_timeout", "git_lock"})


def is_local(runtime: str) -> bool:
    """Whether ``runtime`` is Claude Code on a model server on this machine."""
    from scout.agent_runtimes import registry

    return runtime in registry.LOCAL_RUNTIMES


def _judge_local(lines: Sequence[str], exit_code: int) -> Verdict:
    """A run whose model is on this machine: the same CLI prints the same lines, but a 401, a limit or a dropped
    connection in them is its own server's. The other classes tell the owner about their Claude login, their plan or
    the way to Anthropic, so it is ``unknown``. It is retried when Claude's would be, on the same server."""
    verdict = _first(claude_rules(), lines, exit_code) or _UNKNOWN
    if verdict.failure_class in _LOCAL_CLASSES:
        return verdict
    return Verdict("unknown", verdict.retry, "local_server" if verdict.line else verdict.why, verdict.line)


def judge(
    lines: Sequence[str],
    exit_code: int,
    *,
    runtime: str = "claude-code",
    login_refresh: str = "",
    budget_spent: bool = False,
) -> Verdict:
    """The verdict on one attempt, from the CLI's own ``lines`` (:func:`own_lines`) and its exit code.

    ``login_refresh`` is what a refresh outside the sandbox made after this attempt said
    (``run_login_refresh.RefreshResult.outcome``), never an earlier one's answer. A sign-in race with ``rejected`` is a
    login that has ended: inside the sandbox the two look the same; so is an expired access token (``login_expired``),
    which the wrapper only retries where it can renew the login. Any other outcome, ``failed`` included, leaves the
    race a race. ``budget_spent``: no money is left for another attempt.
    """
    if exit_code == 0:
        return Verdict("ok", False, "ok")
    if is_local(runtime):
        verdict = _judge_local(lines, exit_code)
    elif runtime != "claude-code":
        verdict = _judge_other_runtime(runtime, lines, exit_code)
    else:
        verdict = _first(claude_rules(), lines, exit_code) or _UNKNOWN
    if verdict.why in ("auth_race", "login_expired") and login_refresh == "rejected":
        return Verdict("oauth_expired", False, "login_rejected", verdict.line)
    if budget_spent and verdict.why not in ("login_rejected", "timeout", "usage_limit"):
        return Verdict("budget", False, "budget", verdict.line)
    return verdict


# --- the attempt's output, without the model's words ------------------------------------------------------------------

MAX_ATTEMPT_BYTES = 2_000_000
# As much of the attempt's end as the error is looked for in: the CLI prints it last.
TAIL_CHARS = 20_000
RETRY_BANNER = "=== Claude retry attempt "
# The line claude-with-retry.sh ends a failed run with, whole, whichever way it gave up (a test keeps them in step). It
# is written once the last session has exited, so no session's output comes after it.
_ENDING_RE = re.compile(
    r"^=== (?:(?P<why>Authentication failure \(HTTP 401/403\)|Claude usage limit|Budget spent|Engine gave no answer"
    r"|Failure not classified as transient|Resumed once already|No resume prompt)"
    r" \u2014 no retry \(exit (?P<code>\d+)\)"
    r"|Retry exhausted: \d+ attempts, last exit (?P<last>\d+)) ===$"
)


def read_attempt(log: Path, start: int = 0, end: int | None = None) -> str:
    """``log`` from byte ``start`` to ``end`` (default: to its end), at most the last :data:`MAX_ATTEMPT_BYTES` of it,
    in whole lines; "" when it can't be read, or is shorter than ``start``: it was cut or replaced during the attempt,
    so what is left isn't known to be the attempt's."""
    if not log.is_file():
        return ""
    try:
        with log.open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            stop = size if end is None else max(0, min(end, size))
            first = max(0, start)
            if first > stop:
                return ""
            cut = max(first, stop - MAX_ATTEMPT_BYTES)
            f.seek(cut)
            data = f.read(stop - cut)
    except OSError:
        return ""
    text = data.decode("utf-8", "replace")
    return text.partition("\n")[2] if cut > first else text


def last_messages(vault: Path, name: str, *, started: int, home: Path | None = None) -> list[str]:
    """The text blocks of the last message the model wrote in each of the run's sessions: what ``claude -p`` may have
    printed as the session's answer. ``name`` is the runner's ``--name``. The rows Claude Code writes for its own
    errors (``isApiErrorMessage``, model ``<synthetic>``, no tokens) are not the model's and are left out."""
    from scout.scripts import run_cost

    if not name:
        return []
    found: list[str] = []
    for folder in run_cost.transcript_dirs(vault, run_cost.projects_dir(home)):
        for path in sorted(folder.glob("*.jsonl")):
            try:
                # A regular file only: opening a pipe left there would wait for ever, with the session lock held.
                if not path.is_file() or path.stat().st_mtime < started - 60:
                    continue
                found.extend(_last_message(path, name))
            except OSError:
                continue
    return found


def _last_message(path: Path, name: str) -> list[str]:
    title: str | None = None
    message_id: object = None
    blocks: list[str] = []
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"custom-title"' not in line and '"assistant"' not in line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):  # not JSON, a number too long to read, or nested too deep
                continue
            if not isinstance(row, dict):
                continue
            if row.get("type") == "custom-title":
                title = row.get("customTitle")
            elif texts := _model_text(row):
                if row["message"].get("id") != message_id:
                    message_id, blocks = row["message"].get("id"), []
                blocks.extend(texts)
    return blocks if title == name else []


def _model_text(row: dict[str, Any]) -> list[str]:
    message = row.get("message")
    if row.get("type") != "assistant" or row.get("isApiErrorMessage") or row.get("isSidechain"):
        return []
    if not isinstance(message, dict):
        return []
    model, usage, content = message.get("model"), message.get("usage"), message.get("content")
    spoke = isinstance(usage, dict) and isinstance(usage.get("output_tokens"), int) and usage["output_tokens"] > 0
    if not isinstance(model, str) or model.startswith("<") or not spoke or not isinstance(content, list):
        return []
    return [
        b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ]


def own_lines(text: str, messages: Iterable[str] = ()) -> list[str]:
    """``text``'s lines without the blocks that are one of ``messages``, whole: the CLI's own words.

    Whole blocks, once each, never single lines: the CLI's real error stays even when the model quoted the same one. A
    message that is nothing but a rejected-login line is never taken out: the CLI prints the same line, and leaving out
    its own would lose the sign-in alert."""
    rejected = rejected_login_rule()
    lines = [ln.rstrip() for ln in text.split("\n") if ln.strip()]
    for message in messages:
        said = [ln.rstrip() for ln in message.split("\n") if ln.strip()]
        if not said or all(rejected.find([ln], 1) for ln in said):
            continue
        at = next((i for i in range(len(lines) - len(said) + 1) if lines[i : i + len(said)] == said), None)
        if at is not None:
            del lines[at : at + len(said)]
    return lines


def _tail(lines: list[str]) -> list[str]:
    room, first = TAIL_CHARS, len(lines)
    while first > 0 and room > 0:
        first -= 1
        room -= len(lines[first]) + 1
    return lines[first:]


def _last_attempt(lines: list[str]) -> list[str]:
    """The lines after the last retry banner; all of them when there was no retry."""
    banner = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith(RETRY_BANNER)), None)
    return lines if banner is None else lines[banner + 1 :]


def _ending(lines: list[str], exit_code: int) -> str:
    """Why the wrapper gave up, from the last line it ends a run with, or "". Only the last one, with the run's exit
    code: one a session printed comes before the wrapper's own."""
    for line in reversed(lines):
        if m := _ENDING_RE.match(line):
            return (m["why"] or "Retry exhausted") if int(m["code"] or m["last"]) == exit_code else ""
    return ""


def judge_attempt(
    vault: Path,
    log: Path,
    *,
    exit_code: int,
    start: int | None = None,
    end: int | None = None,
    name: str = "",
    started: int = 0,
    runtime: str = "claude-code",
    login_refresh: str = "",
    budget_spent: bool = False,
) -> Verdict:
    """The verdict on the attempt whose output is ``log[start:end]``; with no ``start``, on the log's last attempt."""
    local = is_local(runtime)
    messages = last_messages(vault, name, started=started) if runtime == "claude-code" or local else []
    lines = own_lines(read_attempt(log, start or 0, end), messages)
    if start is None:
        # No verdict was kept (the store couldn't be written). The line the wrapper ended the run with is all the log
        # says of a login that was rejected outside the sandbox after a sign-in race. Called a race, the slot would be
        # offered again (schedule_tick.REOFFER_FAILURES): a second full session that can't sign in either. With no
        # such line, a rejected login on any attempt names the run: no attempt after it could sign in.
        rejected = rejected_login_rule()
        ending = _ending(lines, exit_code)
        if (
            exit_code != 0
            and not local
            and (ending.startswith("Authentication failure") if ending else rejected.find(lines, exit_code))
        ):
            return Verdict(rejected.failure_class, rejected.retry, rejected.why)
        lines = _last_attempt(lines)
        if ending.startswith("Engine gave no answer"):
            # The run stopped because nobody could say whether a retry would help. A cause that stands by itself (a
            # usage limit, the budget) is still named; one a retry might have got past isn't what ended this run.
            verdict = judge(_tail(lines), exit_code, runtime=runtime)
            if verdict.retry or verdict.failure_class == "unknown":
                return Verdict(ENGINE_UNREACHABLE, False, "no_engine", verdict.line)
            return verdict
    return judge(_tail(lines), exit_code, runtime=runtime, login_refresh=login_refresh, budget_spent=budget_spent)


def limit_line(vault: Path, log: Path, *, exit_code: int, name: str = "", started: int = 0) -> str | None:
    """Claude Code's own line for a limit in a failed claude-code run's last attempt, or None when there is none.

    ``rate-limit-detect.sh`` asks (``scoutctl run-failure limit``), and a line pauses the later runs. The rules are the
    ledger's, but nothing beside the limit hides it: the ledger may name the run for a spent budget or a dropped
    connection, and the limit is there for the next run all the same."""
    if exit_code == 0:
        return None
    lines = own_lines(read_attempt(log), last_messages(vault, name, started=started))
    limits = [r for r in claude_rules() if r.pattern in (USAGE_LIMIT_PATTERN, LIMIT_PATTERN)]
    found = _first(limits, _tail(_last_attempt(lines)), exit_code)
    return found.line if found else None


# --- the wrapper's verdict, for the recorder --------------------------------------------------------------------------

STORE_SCHEMA = 1
STORE_MAX_RUNS = 50
_STATE_PARTS = (".local", "state", "scout")
_CLASS_RE = re.compile(r"^[a-z][a-z_]{0,40}$")


def store_path() -> Path:
    """The folder ``~/.local/state/scout/<RUN_FAILURE_NAME>``, one of ``hook_paths.OWNER_STATE_NAMES``: both layers of
    the run gate refuse a run's write to it, so only the owner's processes (the wrapper) write it. In
    ``$SCOUT_STATE_DIR`` for a test, an eval or a replay. One file per run, so runs of two vaults that save at the same
    moment can't lose each other's."""
    from scout.kb import hook_paths

    return hook_paths.run_failure_store_path(os.environ)


def _store_folder() -> tuple[Path, tuple[str, ...]]:
    from scout.kb import hook_paths

    path, home = store_path(), hook_paths.account_home()
    owned = path.parent == home.joinpath(*_STATE_PARTS)
    return (home, (*_STATE_PARTS, path.name)) if owned else (path.parent, (path.name,))


def _file_name(vault: Path, log: Path) -> str:
    from scout.kb.owner_folder import vault_key

    run = hashlib.sha256(log.name.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return f"{vault_key(vault.resolve())}-{run}.json"


def _load(vault: Path, log: Path) -> dict[str, Any]:
    base, parts = _store_folder()
    try:
        with safe_write.nofollow_dir(base, parts) as fd:
            if fd is None:
                return {}
            with safe_write.open_read(_file_name(vault, log), dir_fd=fd) as f:
                data = json.loads(f.read().decode("utf-8"))
    except (OSError, RuntimeError, ValueError):  # RecursionError is a RuntimeError
        return {}
    return data if isinstance(data, dict) and data.get("schema") == STORE_SCHEMA else {}


def _int(value: Any, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _drop_oldest(fd: int) -> None:
    """Keep the :data:`STORE_MAX_RUNS` newest verdicts. Best effort: another wrapper may be doing the same."""
    found: list[tuple[float, str]] = []
    for name in os.listdir(fd):
        with contextlib.suppress(OSError):
            if name.endswith(".json"):
                found.append((os.stat(name, dir_fd=fd, follow_symlinks=False).st_mtime, name))
    for _mtime, name in sorted(found, reverse=True)[STORE_MAX_RUNS:]:
        with contextlib.suppress(OSError):
            os.unlink(name, dir_fd=fd)


def _size(log: Path) -> int:
    try:
        return log.stat().st_size
    except OSError:
        return 0


def remember(
    vault: Path, log: Path, exit_code: int, verdict: Verdict, *, end: int | None = None, now: int | None = None
) -> bool:
    """Keep ``verdict`` as the run's last one; False when it can't be written (the recorder then judges the log
    itself). ``end`` is the byte of the log where the judged attempt's output ends (default: the log's end)."""
    entry = {
        "schema": STORE_SCHEMA,
        "at": int(time.time()) if now is None else now,
        "log": log.name,
        "to": _size(log) if end is None else end,
        "exit_code": exit_code,
        "class": verdict.failure_class,
    }
    try:
        base, parts = _store_folder()
        with safe_write.nofollow_dir(base, parts, create=True, mode=0o700) as fd:
            if fd is None:  # pragma: no cover - create=True makes it or raises
                return False
            data = (json.dumps(entry) + "\n").encode()
            safe_write.atomic_write_bytes_at(fd, _file_name(vault, log), data, mode=0o600)
            _drop_oldest(fd)
    except (OSError, RuntimeError):
        return False
    return True


def _judged_last(log: Path, end: int) -> bool:
    """Whether the attempt whose output ends at byte ``end`` of ``log`` is the run's last one: the wrapper announces
    every later one after it. False too for a log that is shorter than that now, which can't say."""
    if end < 0 or not log.is_file():
        return False
    try:
        with log.open("rb") as f:
            if f.seek(0, os.SEEK_END) < end:
                return False
            f.seek(end)
            return not any(line.startswith(RETRY_BANNER.encode()) for line in f)
    except OSError:
        return False


def recorded(vault: Path, log: Path, exit_code: int, *, started: int, now: int | None = None) -> str | None:
    """The class the wrapper gave this run's last attempt, or None: another run's or attempt's, or none was kept."""
    entry = _load(vault, log)
    latest = (int(time.time()) if now is None else now) + 60
    klass = entry.get("class")
    ours = (
        entry.get("log") == log.name
        and entry.get("exit_code") == exit_code
        and 0 < started <= _int(entry.get("at"), 0) <= latest
    )
    if not ours or not isinstance(klass, str) or not _CLASS_RE.match(klass):
        return None
    return klass if _judged_last(log, _int(entry.get("to"), -1)) else None


def recorded_or_judged(
    vault: Path, log: Path, *, exit_code: int, started: int, name: str = "", runtime: str = "claude-code"
) -> str:
    """The class for the run's ledger row."""
    if exit_code == 0:
        return "ok"
    kept = recorded(vault, log, exit_code, started=started)
    if kept == "auth_race" and _ending(read_attempt(log).split("\n"), exit_code).startswith("Authentication failure"):
        # The refresh outside the sandbox found the login ended after that verdict, and the second one wasn't kept.
        return "oauth_expired"
    if kept is not None:
        return kept
    return judge_attempt(vault, log, exit_code=exit_code, name=name, started=started, runtime=runtime).failure_class
