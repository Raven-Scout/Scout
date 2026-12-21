"""Tool uses from a run's recorded session, and the connector calls they made.

The session is JSONL (``claude -p --output-format stream-json``) with ``assistant`` entries holding ``tool_use``
blocks and ``user`` entries holding the matching ``tool_result``, each stamped with the time it was made.

What a call was about is shown only when it has the shape of an identifier that connector uses (a Slack channel
id, a ticket key, ``org/repo#N``). Anything else, a title or an address or a query, is left out, and so is the
name of a connector Scout doesn't know.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import Any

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
# Some connectors put their name on their tools (slack_read_channel). It names the connector when the server
# doesn't (a claude.ai connector can be served under a bare UUID), and is left out of the tool's label.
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
    {"get", "list", "search", "read", "fetch", "find", "query", "view", "describe", "lookup", "download"}
)
SEND_VERBS = frozenset(
    {
        "send", "post", "reply", "create", "update", "save", "add", "delete", "remove", "schedule", "react",
        "label", "unlabel", "move", "edit", "upload", "archive", "mark", "write", "respond", "comment", "close",
        "merge", "assign", "set", "trash", "forward", "draft", "share", "invite", "complete", "apply",
    }
)  # fmt: skip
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
_GH_SEARCHES = frozenset({"prs", "issues", "code", "commits", "repos"})
_GH_NUMBERED = frozenset({"view", "diff", "checks"})  # `gh pr view 57`: the number right after names the thing
_GH_LOCAL = frozenset({"auth", "config", "alias", "extension", "completion", "version", "help", "browse"})
_REPO = re.compile(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*")
# Splitting a shell line into commands.
_OPERATORS = "();<>|&`\n"
_HEREDOC = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*)\n(?:.*?\n)?[ \t]*\3(?=\n|$)", re.DOTALL)
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=.*", re.DOTALL)
_KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{"})
_WRAPPERS = frozenset({"timeout", "gtimeout", "nice", "env", "command", "sudo", "time", "nohup", "exec", "xargs"})
_SHELLS = frozenset({"bash", "sh", "zsh"})
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)")  # inside a quoted word

FAILED = "failed"
NO_RESULT = "no result"  # the run was cut off before the call answered
MAY_HAVE_FAILED = "may have failed"  # one of several commands on a line that failed


@dataclass(frozen=True)
class ToolUse:
    seq: int
    name: str
    input: dict[str, Any]
    ts: float | None
    error: str = ""  # "", FAILED or NO_RESULT


@dataclass(frozen=True)
class Call:
    """One connector call, as the replay may show it."""

    connector: str
    kind: str  # read, send, draft, or call when its name doesn't say
    what: str
    error: str = ""


def _ts(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_tool_uses(lines: Iterable[str]) -> list[ToolUse]:
    """Every tool use, in order, with how it ended."""
    pending: list[tuple[str, str, dict[str, Any], float | None]] = []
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
                raw = block.get("input")
                inp = raw if isinstance(raw, dict) else {}
                pending.append((str(block.get("id", "")), str(block.get("name", "")), inp, _ts(entry.get("timestamp"))))
            elif entry.get("type") == "user" and block.get("type") == "tool_result":
                ended[str(block.get("tool_use_id", ""))] = FAILED if block.get("is_error") else ""
    return [
        ToolUse(i, name, inp, ts, ended.get(uid, NO_RESULT if uid else ""))
        for i, (uid, name, inp, ts) in enumerate(pending)
    ]


def calls_of(use: ToolUse) -> list[Call]:
    """The connector calls a tool use made: one for an MCP tool, one per ``gh`` command for a shell line, none for
    vault and engine work."""
    if use.name == "Bash":
        found = [c for words in _commands(str(use.input.get("command", ""))) if (c := _gh_call(words))]
        error = MAY_HAVE_FAILED if use.error == FAILED and len(found) > 1 else use.error
        return [Call(c.connector, c.kind, c.what, error) for c in found]
    if not use.name.startswith("mcp__") or use.name.count("__") < 2:
        return []
    _, server, tool = use.name.split("__", 2)
    words = _tool_words(tool)
    connector = _connector(server, words[0])
    if connector is None:
        return []
    if len(words) > 1 and words[0] in _TOOL_PREFIXES:
        words = words[1:]
    verb = words[0]
    kind = "read" if verb in READ_VERBS else "send" if verb in SEND_VERBS else "call"
    if kind == "send" and {"draft", "drafts"} & set(words):
        kind = "draft"
    return [Call(connector, kind, _what(use, connector, kind, words), use.error)]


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
    return known or _TOOL_PREFIXES.get(first_word) or OTHER


def _what(use: ToolUse, connector: str, kind: str, words: Sequence[str]) -> str:
    """A channel id, a ticket key, or the tool's name. A connector Scout doesn't know shows only the verb: a custom
    tool's name can say who it is for."""
    if connector == OTHER:
        return words[0] if kind != "call" else "a tool"
    if kind == "read":
        keys, shape = _TARGETS.get(connector, ((), _TICKET))
        for key in keys:
            value = use.input.get(key)
            if isinstance(value, str) and shape.fullmatch(value):
                return value
    return " ".join(words)[:TARGET_MAX]


def _commands(line: str) -> list[list[str]]:
    """The commands on a shell line, each as its words: quotes honoured, here-documents and redirections dropped,
    and the commands inside ``bash -c '…'`` and ``"$(…)"`` included."""
    text = _HEREDOC.sub(r"\1", line).replace("\\\n", " ")
    text = re.sub(r"(?<=\s)\d+(?=[<>])", "", text)  # 2>&1
    lexer = shlex.shlex(text, posix=True, punctuation_chars=_OPERATORS)
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    commands: list[list[str]] = [[]]
    try:
        skip = False
        for word in lexer:
            if set(word) <= set(_OPERATORS):
                skip = bool({"<", ">"} & set(word))  # the next word is a file, not an argument
                if not skip:
                    commands.append([])
            elif skip:
                skip = False
            else:
                commands[-1].append(word)
    except ValueError:
        pass  # an open quote: the commands before it still count
    found: list[list[str]] = []
    for words in filter(None, commands):
        inner = [text for word in words for text in _SUBSTITUTION.findall(word)]
        if words[0].rsplit("/", 1)[-1] in _SHELLS:
            inner += [script for flag, script in pairwise(words) if re.fullmatch(r"-\w*c", flag)]
        found += [words, *(command for text in inner for command in _commands(text))]
    return found


def _gh_args(words: Sequence[str]) -> list[str] | None:
    """The arguments of a ``gh`` command, seen through ``VAR=x``, ``timeout 10`` and a path to gh; else None."""
    i = 0
    while i < len(words):
        word = words[i]
        if word in _KEYWORDS or _ASSIGNMENT.fullmatch(word):
            i += 1
        elif word in _WRAPPERS:
            i += 1
            while i < len(words) and (
                words[i].startswith(("-", "{")) or re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", words[i])
            ):
                i += 1
        else:
            return list(words[i + 1 :]) if word.rsplit("/", 1)[-1] == "gh" else None
    return None


def _gh_call(words: Sequence[str]) -> Call | None:
    """What a ``gh`` command did, in fixed words: ``example-org/api#57``, ``pr list example-org/api``, ``api``.
    Never a path, query, title or body."""
    args = _gh_args(words)
    if args is None:
        return None
    rest: list[str] = []
    repo = ""
    i = 0
    while i < len(args):
        arg = args[i]
        value = None
        if arg in ("-R", "--repo"):
            value, i = (args[i + 1] if i + 1 < len(args) else ""), i + 1
        elif arg.startswith("--repo="):
            value = arg.removeprefix("--repo=")
        elif re.match(r"-R[^-]", arg):
            value = arg[2:]
        if value is None:
            rest.append(arg)
        elif _REPO.fullmatch(value) and ".." not in value:
            repo = value
        i += 1
    if not rest or rest[0].startswith("-") or rest[0] in _GH_LOCAL or {"--help", "-h"} & set(rest):
        return None
    group = rest[0]
    if group == "api":
        return Call("github", _gh_api_kind(rest[1:]), "api")
    if group == "status":
        return Call("github", "read", "status")
    if group not in _GH_GROUPS:
        return Call("github", "call", "gh")
    word = rest[1] if len(rest) > 1 else ""
    if group == "search":
        return Call("github", "read", f"search {word}" if word in _GH_SEARCHES else "search")
    kind = "read" if word in _GH_READS else "send" if word in _GH_SENDS else "call"
    if repo and word in _GH_NUMBERED and len(rest) > 2 and re.fullmatch(r"\d{1,9}", rest[2]):
        return Call("github", kind, f"{repo}#{rest[2]}"[:TARGET_MAX])
    label = " ".join(p for p in (group, word if kind != "call" else "", repo) if p)
    return Call("github", kind, label[:TARGET_MAX])


def _gh_api_kind(args: Sequence[str]) -> str:
    """A read unless the call names another method or sends fields. GraphQL sends fields to read, too, so there
    the query itself decides; one that isn't on the line is a plain call."""
    method = ""
    fields: list[str] = []
    for i, arg in enumerate(args):
        after = args[i + 1] if i + 1 < len(args) else ""
        if arg in ("-X", "--method"):
            method = after
        elif arg.startswith("--method="):
            method = arg.removeprefix("--method=")
        elif re.match(r"-X\w", arg):
            method = arg[2:]
        elif arg in ("-f", "-F", "--field", "--raw-field", "--input"):
            fields.append(after)
        elif arg.startswith(("--field=", "--raw-field=", "--input=")):
            fields.append(arg.split("=", 1)[1])
        elif re.match(r"-[fF]\w", arg):
            fields.append(arg[2:])
    if "graphql" in args:
        query = next((f.removeprefix("query=").strip() for f in fields if f.startswith("query=")), "")
        if not query or query.startswith("@"):
            return "call"
        return "send" if re.search(r"(?:^|\})\s*mutation\b", query) else "read"
    if method:
        return "read" if method.upper() in ("GET", "HEAD") else "send"
    return "send" if fields else "read"
