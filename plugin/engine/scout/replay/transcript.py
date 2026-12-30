"""Tool uses from a run's recorded session, and the connector calls they made.

The session is JSONL (``claude -p --output-format stream-json``) with ``assistant`` entries holding ``tool_use``
blocks and ``user`` entries holding the matching ``tool_result``, each stamped with the time it was made.

What a call was about is shown only when it has the shape of an identifier that connector uses (a Slack channel
id, a ticket key, ``org/repo#N``). Anything else, a title or an address or a query, is left out, and so is the
name of a connector Scout doesn't know. A tool's own name is shown only when it is made of ordinary words
(:data:`_WORDS`): a custom server's tool can be named after a client.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from scout.replay.shell import ALONE, LAST, PIPED, UNKNOWN, commands

_STARTERS = frozenset({"Agent", "Task", "Workflow"})  # tools whose work is in transcripts of its own
OTHER = "other"  # a connector Scout doesn't know: its name is the owner's business
# An MCP server's name → the connector it is. claude.ai serves its connectors as claude_ai_<Name>, a plugin its
# servers as plugin_<plugin>_<server>.
_SERVERS = {
    "slack": "slack",
    "linear": "linear",
    "calendar": "calendar",
    "google_calendar": "calendar",
    "gmail": "gmail",
    "granola": "granola",
    "drive": "drive",
    "google_drive": "drive",
    "github": "github",
    "notion": "notion",
    "jira": "jira",
    "atlassian": "atlassian",
    "fathom": "fathom",
}
_VAULT_SERVERS = frozenset({"scout", "scoutkb", "scout_kb", "scout-kb"})  # the vault itself, not a connector
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Some connectors put their name on their tools (slack_read_channel). It names the connector when claude.ai serves
# it under a bare UUID, never for a server with a name of its own, and is left out of the tool's label.
_TOOL_PREFIXES = {
    "slack": "slack",
    "gmail": "gmail",
    "gcal": "calendar",
    "google": "",
    "linear": "linear",
    "github": "github",
    "notion": "notion",
    "drive": "drive",
    "granola": "granola",
    "jira": "jira",
    "fathom": "fathom",
}
CONNECTORS = frozenset({*_SERVERS.values(), *(v for v in _TOOL_PREFIXES.values() if v), OTHER})  # every name
# What a call may name, per connector: the argument, and the only shape its value may have.
_TICKET = re.compile(r"[A-Z][A-Z0-9]{1,9}-\d{1,7}")
_TARGETS: dict[str, tuple[tuple[str, ...], re.Pattern[str]]] = {
    "slack": (("channel_id", "channel"), re.compile(r"[CDG][A-Z0-9]{7,12}")),
    "linear": (("id", "issueId", "issue_id", "identifier"), _TICKET),
    "jira": (("issueIdOrKey", "issueKey", "issue_key", "id"), _TICKET),
    "atlassian": (("issueIdOrKey", "issueKey", "issue_key"), _TICKET),
}
TARGET_MAX = 60
# A connector call replays as a read only when its verb says it reads. Anything else that a connector does
# (send, react, label, schedule, move …) is a send; a verb in neither list is shown as a plain call.
READ_VERBS = frozenset(
    {"get", "list", "search", "read", "fetch", "find", "query", "view", "describe", "lookup", "download", "retrieve"}
)
SEND_VERBS = frozenset(
    {
        "send", "post", "reply", "create", "update", "save", "add", "delete", "remove", "schedule", "react",
        "label", "unlabel", "move", "edit", "upload", "archive", "mark", "write", "respond", "comment", "close",
        "merge", "assign", "set", "trash", "forward", "draft", "share", "invite", "complete", "apply", "upsert",
        "submit", "resolve", "restore", "pin",
    }
)  # fmt: skip
_SENDS_FOR_SURE = frozenset({"send", "create", "update", "delete", "remove", "trash", "write", "edit", "merge"})
# The words a tool's name may show besides its verb. A name with any other word shows only the verb.
_WORDS = (
    READ_VERBS
    | SEND_VERBS
    | frozenset(
        """
        account activity all and attachment attachments availability board boards by calendar calendars canvas channel
        channels comment comments commit commits content conversation conversations cycle cycles database databases
        diff doc docs document documents draft drafts email emails emoji emojis entities event events file files folder
        folders for free from granola group groups history id in info initiative initiatives issue issues item items
        jira jql label labels link links list lists me meeting meetings member members mention mentions message messages
        metadata milestone milestones my new note notes of or page pages participants permission permissions preferences
        private profile project projects public pull reaction reactions recent record records replies request requests
        repo repos repository resource resources review reviews sprint sprints star status statuses suggest summary
        task tasks team teams thread threads time to transcript transcripts transition transitions unread user users
        using version versions visible with workflow worklog workspace
        """.split()
    )
)
# gh, by its fixed command words only.
_GH_GROUPS = frozenset({"pr", "issue", "run", "repo", "release", "workflow", "search", "api", "project", "label"})
_GH_READS = frozenset(
    {"view", "list", "status", "diff", "checks", "watch", "download", "clone", "checkout", "item-list", "field-list"}
)
_GH_SENDS = frozenset(
    {
        "create", "comment", "review", "merge", "close", "reopen", "edit", "ready", "delete", "rerun", "cancel",
        "upload", "fork", "sync", "run", "enable", "disable", "develop", "lock", "unlock", "pin", "unpin",
        "transfer", "archive", "rename", "item-add", "item-edit", "item-delete", "item-archive", "item-create",
    }
)  # fmt: skip
# gh's options whose value is free text: it may look like an option, but isn't one.
_GH_TEXT = frozenset({"-b", "--body", "-F", "--body-file", "-t", "--title", "-n", "--notes", "--subject"})
_GH_SEARCHES = frozenset({"prs", "issues", "code", "commits", "repos"})
# `gh pr view 57`: the number right after names the thing. (`gh run view 57` names a run, not #57.)
_GH_NUMBERED = {"pr": frozenset({"view", "diff", "checks"}), "issue": frozenset({"view"})}
_GH_LOCAL = frozenset({"auth", "config", "alias", "extension", "completion", "version", "help", "browse"})
_REPO = re.compile(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*")
# `gh api`'s options that take a value, short and long. The rest are switches.
_API_SHORT = {"X": "method", "H": "header", "F": "field", "f": "field", "q": "jq", "p": "preview", "t": "template"}
_API_LONG = {
    "method": "method", "header": "header", "field": "field", "raw-field": "field", "input": "input", "jq": "jq",
    "preview": "preview", "template": "template", "cache": "cache", "hostname": "hostname",
}  # fmt: skip
_GRAPHQL_NOISE = re.compile(r'"""(?:.|\n)*?"""|"(?:\\.|[^"\\\n])*"|#[^\n]*')  # strings and comments

FAILED = "failed"
NO_RESULT = "no result"  # the run was cut off before the call answered
MAYBE = "may not have run or may have failed"  # on a line whose exit status isn't its own (scout.replay.shell)
UNCLEAR = (NO_RESULT, MAYBE)


@dataclass(frozen=True)
class ToolUse:
    seq: int
    name: str
    input: dict[str, Any]
    ts: float | None
    error: str = ""  # "", FAILED or NO_RESULT
    uid: str = ""


@dataclass(frozen=True)
class Call:
    """One connector call, as the replay may show it."""

    connector: str
    kind: str  # read, send, draft, or call when its name doesn't say
    what: str
    error: str = ""  # "", FAILED or one of UNCLEAR


def _ts(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_tool_uses(lines: Iterable[str]) -> list[ToolUse]:
    """Every tool use, in order, with how it ended. One that appears twice (a resumed session starts with a copy of
    what came before) counts once."""
    pending: list[tuple[str, str, dict[str, Any], float | None]] = []
    seen: set[str] = set()
    ended: dict[str, str] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if entry.get("type") == "assistant" and block.get("type") == "tool_use":
                uid = str(block.get("id", ""))
                if uid in seen:
                    continue
                seen |= {uid} - {""}
                raw = block.get("input")
                inp = raw if isinstance(raw, dict) else {}
                pending.append((uid, str(block.get("name", "")), inp, _ts(entry.get("timestamp"))))
            elif entry.get("type") == "user" and block.get("type") == "tool_result":
                ended[str(block.get("tool_use_id", ""))] = FAILED if block.get("is_error") else ""
    return [
        ToolUse(i, name, inp, ts, ended.get(uid, NO_RESULT if uid else ""), uid)
        for i, (uid, name, inp, ts) in enumerate(pending)
    ]


def transcript_of(lines: Sequence[str]) -> tuple[bool, set[str]]:
    """(whether a transcript is there in full, the names of the ones its session started): ``agent-<id>.jsonl`` for a
    subagent, the folder's name for a workflow, "?" for one it doesn't name."""
    answered = False
    starts: set[str] = set()
    started: set[str] = set()
    entry: Any = None
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            entry = None  # the last line of one that was cut off
        if not isinstance(entry, dict):
            continue
        answered = answered or entry.get("type") == "assistant"
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        result = entry.get("toolUseResult")
        result = result if isinstance(result, dict) else {}
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") in _STARTERS:
                starts.add(str(block.get("id", "")))
            elif block.get("type") == "tool_result":
                if agent := result.get("agentId"):
                    started.add(f"agent-{agent}.jsonl")
                elif folder := result.get("transcriptDir"):
                    started.add(str(folder).rstrip("/").rsplit("/", 1)[-1])
                elif str(block.get("tool_use_id", "")) in starts and not block.get("is_error"):  # a refusal starts none
                    started.add("?")
    return answered and isinstance(entry, dict), started


def calls_of(use: ToolUse) -> list[Call]:
    """The connector calls a tool use made: one for an MCP tool, one per ``gh`` command for a shell line, none for
    vault and engine work."""
    if use.name == "Bash":
        return _shell_calls(use)
    if not use.name.startswith("mcp__") or use.name.count("__") < 2:
        return []
    _, server, tool = use.name.split("__", 2)
    words = _tool_words(tool)
    connector = _connector(server, words[0])
    if connector is None:
        return []
    if len(words) > 1 and words[0] in _TOOL_PREFIXES and connector != OTHER:
        words = words[1:]
    kind = _kind(words)
    return [Call(connector, kind, _what(use, connector, kind, words), use.error)]


def _shell_calls(use: ToolUse) -> list[Call]:
    """A send counts as done only when the line's exit status is its own. A read may feed a pipe
    (``gh pr view 57 | head``): it ran, and had it failed, it would have changed nothing."""
    background = bool(use.input.get("run_in_background"))  # its result only says that it started
    ended = use.error or (NO_RESULT if background else "")
    calls = []
    for command in commands(str(use.input.get("command", ""))):
        if (call := _gh_call(command.words)) is None:
            continue
        if command.place == ALONE or (command.place == LAST and ended != FAILED):
            error = ended
        else:
            error = "" if command.place == PIPED and call.kind == "read" and not ended else MAYBE
        calls.append(Call(call.connector, call.kind, call.what, error))
    return calls


def _kind(words: Sequence[str]) -> str:
    """What a tool does, by its name's words."""
    verb, rest = words[0], words[1:]
    if verb in READ_VERBS:
        if len(rest) > 1 and rest[0] in ("or", "and") and rest[1] in SEND_VERBS:
            return "send"  # get_or_create_channel
        return "call" if _SENDS_FOR_SURE & set(rest) else "read"
    if verb not in SEND_VERBS:
        return "call"
    if verb == "send":  # send_message_draft makes a draft; send_draft sends one
        return "draft" if len(rest) > 1 and rest[-1] == "draft" else "send"
    drafts = verb == "draft" or (verb in ("create", "update", "save", "edit", "write") and "draft" in rest)
    return "draft" if drafts and not {"send", "and"} & set(rest) else "send"


def _tool_words(tool: str) -> list[str]:
    """``slack_read_channel``, ``notion-search`` and ``searchJiraIssues`` alike, as lower-case words."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", tool)
    return [w for w in re.split(r"[\s_-]+", spaced.lower()) if w] or ["call"]


def _connector(server: str, first_word: str) -> str | None:
    name = server.lower().removeprefix("claude_ai_")
    names = [name, *reversed(name.split("_"))] if name.startswith("plugin_") else [name]
    if _VAULT_SERVERS & set(names):
        return None
    known = next((_SERVERS[n] for n in names if n in _SERVERS), "")
    return known or (_UUID.fullmatch(name) and _TOOL_PREFIXES.get(first_word)) or OTHER


def _what(use: ToolUse, connector: str, kind: str, words: Sequence[str]) -> str:
    """A channel id, a ticket key, or the tool's name. A connector Scout doesn't know, or a name with a word that
    isn't an ordinary one, shows only the verb: a custom tool's name can say who it is for."""
    if kind == "read":
        keys, shape = _TARGETS.get(connector, ((), _TICKET))
        for key in keys:
            value = use.input.get(key)
            if isinstance(value, str) and shape.fullmatch(value):
                return value
    if connector != OTHER and set(words) <= _WORDS:
        return " ".join(words)[:TARGET_MAX]
    return words[0] if words[0] in READ_VERBS | SEND_VERBS else "a tool"


def _gh_call(words: Sequence[str]) -> Call | None:
    """What a ``gh`` command did, in fixed words: ``example-org/api#57``, ``pr list example-org/api``, ``api``.
    Never a path, query, title or body."""
    if words[0].rsplit("/", 1)[-1] != "gh":
        return None
    args = words[1:]
    rest: list[str] = []
    repo = ""
    i = 0
    while i < len(args):
        arg = args[i]
        value = None
        if arg in _GH_TEXT:
            rest += args[i : i + 2]
            i += 2
            continue
        if arg in ("--help", "-h"):
            return None
        if arg in ("-R", "--repo"):
            value, i = (args[i + 1] if i + 1 < len(args) else ""), i + 1
        elif arg.startswith("--repo="):
            value = arg.removeprefix("--repo=")
        elif re.match(r"-R[^-]", arg):
            value = arg[2:].removeprefix("=")
        if value is None:
            rest.append(arg)
        elif _REPO.fullmatch(value) and ".." not in value:
            repo = value
        i += 1
    if not rest or rest[0].startswith("-") or rest[0] in _GH_LOCAL:
        return None
    group = rest[0]
    if group == "api":
        return Call("github", _gh_api_kind(rest[1:]), "api")
    if group == "status":
        return Call("github", "read", "status")
    if group not in _GH_GROUPS:
        return Call("github", "call", "gh")
    word = rest[1] if len(rest) > 1 else ""
    if word == "create" and {"--web", "-w"} & set(rest):
        return None  # it only opens a browser, where the person creates it or not
    if group == "search":
        return Call("github", "read", f"search {word}" if word in _GH_SEARCHES else "search")
    kind = "read" if word in _GH_READS else "send" if word in _GH_SENDS else "call"
    if (group, word) == ("label", "clone"):
        kind = "send"  # it copies the labels to this repository
    elif (group, word) == ("issue", "develop") and {"-l", "--list"} & set(rest):
        kind = "read"
    elif "--dry-run" in rest:
        kind = "call"
    if repo and word in _GH_NUMBERED.get(group, ()) and len(rest) > 2 and re.fullmatch(r"\d{1,9}", rest[2]):
        return Call("github", kind, f"{repo}#{rest[2]}"[:TARGET_MAX])
    label = " ".join(p for p in (group, word if kind != "call" else "", repo) if p)
    return Call("github", kind, label[:TARGET_MAX])


def _api_options(args: Sequence[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """``gh api``'s arguments as gh reads them: (the plain ones, (option, value) pairs). Short options may be run
    together (``-iXDELETE``) and take ``=`` before the value."""
    plain: list[str] = []
    options: list[tuple[str, str]] = []
    i = 0
    while i < len(args):
        arg, i = args[i], i + 1
        name, value = "", ""
        if arg == "--":
            plain += args[i:]
            break
        if arg.startswith("--"):
            long, given, value = arg[2:].partition("=")
            name = _API_LONG.get(long, "")
        elif arg.startswith("-") and len(arg) > 1:
            at = next((k for k, c in enumerate(arg) if c in _API_SHORT), 0)
            name = _API_SHORT[arg[at]] if at else ""
            given = arg[at + 1 :]
            value = given.removeprefix("=")
        else:
            plain.append(arg)
        if name:
            if not given:
                value, i = args[i] if i < len(args) else "", i + 1
            options.append((name, value))
    return plain, options


def _gh_api_kind(args: Sequence[str]) -> str:
    """A read unless the call names another method or sends fields. GraphQL sends fields to read, too, so there
    the query itself decides. What isn't on the line (a file, a variable) can't be told: a plain call."""
    plain, options = _api_options(args)
    fields = [value for name, value in options if name in ("field", "input")]
    if any(name == "header" and "method-override" in value.lower() for name, value in options):
        return "call"
    endpoint = plain[0] if plain else ""
    if endpoint.rstrip("/").rsplit("/", 1)[-1] == "graphql":
        return _graphql_kind([f.removeprefix("query=") for f in fields if f.startswith("query=")])
    methods = [value.upper() for name, value in options if name == "method"]
    if methods:
        return "read" if methods[-1] in ("GET", "HEAD") else "call" if UNKNOWN in methods[-1] else "send"
    if any(UNKNOWN in a and not a.strip(UNKNOWN) for a in plain):
        return "call"  # `gh api $args`: the options may be in there
    return "send" if fields else "read"


def _graphql_kind(queries: Sequence[str]) -> str:
    text = _GRAPHQL_NOISE.sub(" ", " ".join(queries))
    if re.search(r"\bmutation\b", text):
        return "send"
    whole = re.match(r"\s*(?:query|fragment|subscription)\b|\s*\{", text)
    return "read" if whole and UNKNOWN not in text else "call"
