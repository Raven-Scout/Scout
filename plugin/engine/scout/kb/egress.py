"""What a scheduled run's shell command sends off the machine, for the run gate (defence in depth, 2026-11-28).

A scheduled run never pushes, opens a pull request, uploads a file or reads a token (Jordan, 2026-11-28): engine
branches are pushed by the run broker, outside the run. The real control is the run's environment, which
``scripts/claude-with-retry.sh`` strips of every push credential (no credential helper, no askpass, every push URL
rewritten to ``scout-run-no-push://``, no ``GH_TOKEN``, an empty ``GH_CONFIG_DIR``), and the write sandbox, which
denies reads of gh's and git's credential stores (:mod:`scout.sandbox.profile`). Command text can't close this class
(a script the run writes, a copied binary), so this module only adds a gate on the forms a run would type: the gate
refuses them with a reason that says what to do instead, and records the form.

:func:`classify` reads one command's program and arguments (prefixes, assignments and keywords already stripped,
``name`` its program as :func:`scout.kb.raw_read._command_name` folds it) and returns the form it is, or None for a
read-only request, with the words that may name a local file: the gate judges each as a KB read, since a KB path
anywhere in a network command is one. Over-matching is the safe side here; an ordinary GET (``curl -s https://…``,
``gh pr view``, ``gh api /repos/…``) passes.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path

UPLOAD = "a network upload"
GH_WRITE = "a GitHub write"
PUSH = "a git push"
TOKEN = "a credential read"
FORMS = (UPLOAD, GH_WRITE, PUSH, TOKEN)

# Programs that move bytes to another host whatever their flags: a raw socket sends its stdin, an FTP or SFTP
# session can `put`. `nc -z` (a port check) sends nothing.
_RAW_SOCKETS = {"nc", "ncat", "netcat", "socat", "telnet", "sftp", "ftp", "lftp", "tftp"}
_HTTPIE = {"http", "https", "xh", "xhs"}
_COPY_TO_HOST = {"scp", "rsync"}
NETWORK_PROGRAMS = frozenset({"curl", "wget", "gh", "security", *_RAW_SOCKETS, *_HTTPIE, *_COPY_TO_HOST})

_READ_METHODS = {"GET", "HEAD", "OPTIONS"}

# curl: the options that send a body or a file, and every short option that takes a value (so `-sSo out -d x`
# and `-XPOST` read right).
_CURL_SEND_LONG = re.compile(
    r"^--(?:data(?:-[a-z]+)?|form(?:-string)?|upload-file|json|url-query|mail-rcpt|mail-from|mail-auth|config)(?:=|$)"
)
_CURL_SEND_SHORT = set("dFTK")
_CURL_VALUE_SHORT = set("AbcCdDeEFHKmoPQrtTuUwxXyYz")

# wget: what makes it send.
_WGET_SEND_LONG = re.compile(r"^--(?:post-data|post-file|body-data|body-file)(?:=|$)")
_WGET_EXECUTE_SEND = re.compile(r"(?i)\b(?:post_?data|post_?file|body_?data|body_?file|method)\s*=")

# httpie / xh: a request item that is a body field or a file (`a=b`, `a:=1`, `f@x`, `a=@x`, `a:=@x`), not a header
# (`A:b`) or a query parameter (`a==b`).
_HTTPIE_BODY_ITEM = re.compile(r"^[^=:@\s]*(?:=(?!=)|:=|@)")
_HTTPIE_SEND_FLAGS = {"-f", "--form", "--multipart", "--raw", "--offline"}
_HTTPIE_VALUE_FLAGS = {"-a", "--auth", "-A", "--auth-type", "-o", "--output", "--session", "--session-read-only",
                       "--proxy", "--cert", "--cert-key", "--verify", "--pretty", "-s", "--style", "-p", "--print",
                       "--timeout", "--max-redirects", "--boundary", "--format-options"}  # fmt: skip

# gh: the read-only subcommands of each group. Anything else (create, edit, comment, merge, close, delete, sync,
# fork, set, run, rerun…), and any group not listed, is a write or unknown: refused (fail closed).
_GH_READS: dict[str, frozenset[str]] = {
    "pr": frozenset({"view", "list", "diff", "checks", "status"}),
    "issue": frozenset({"view", "list", "status"}),
    "repo": frozenset({"view", "list"}),
    "release": frozenset({"view", "list"}),
    "gist": frozenset({"view", "list"}),
    "run": frozenset({"view", "list", "watch"}),
    "workflow": frozenset({"view", "list"}),
    "label": frozenset({"list"}),
    "cache": frozenset({"list"}),
    "ruleset": frozenset({"view", "list", "check"}),
    "project": frozenset({"view", "list", "field-list", "item-list"}),
    "org": frozenset({"list"}),
    "secret": frozenset({"list"}),
    "variable": frozenset({"list", "get"}),
    "config": frozenset({"get", "list"}),
    "extension": frozenset({"list", "search", "browse"}),
}
_GH_WHOLE_READS = {"search", "status", "help", "version", "--version", "--help", "-h", "completion"}
_GH_VALUE_FLAGS = {"-R", "--repo", "-H", "--header", "-q", "--jq", "-t", "--template", "--hostname", "-p",
                   "--preview", "--cache", "-L", "--limit", "-s", "--state", "-A", "--author", "-B", "--base",
                   "-l", "--label", "--json", "-b", "--branch"}  # fmt: skip
_GH_API_SEND = re.compile(r"^(?:-[fF]|--field|--raw-field|--input)(?:=|$)|^-[fF].")

# git: the subcommands that push or hand out a credential, and the dashed programs that do it themselves.
_GIT_PUSH = {"push", "send-pack", "http-push"}
_GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--attr-source", "--exec-path",
                      "--config-env", "--super-prefix", "--list-cmds"}  # fmt: skip

# security (macOS's keychain tool): the reads that print a secret.
_SECURITY_SECRET = {"find-generic-password", "find-internet-password", "dump-keychain", "export", "export-keychain"}
_SECURITY_PRINTS = re.compile(r"^-[A-Za-z]*[wg]")

# A remote operand of scp/rsync: `host:path`, `user@host:path`, `host::module`, `rsync://…`, `scp://…`.
_REMOTE = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|(?:[^/:@\s]+@)?\[?[A-Za-z0-9._-]+\]?::?)")


def git_dashed(name: str) -> str | None:
    """The form a dashed git program is (``git-remote-https``, ``git-credential-osxkeychain``), else None."""
    if not name.startswith("git-"):
        return None
    sub = name[4:]
    if sub.startswith("credential"):
        return TOKEN
    if sub in _GIT_PUSH or sub.startswith("remote-") or sub == "receive-pack":
        return PUSH
    return None


def git_form(args: Sequence[str]) -> str | None:
    """The form a ``git`` call with ``args`` is: :data:`PUSH` for a push, :data:`TOKEN` for ``git credential``."""
    i = 0
    while i < len(args):
        word = args[i]
        if word in _GIT_VALUE_OPTIONS:
            i += 2
            continue
        if word.startswith("-"):
            i += 1
            continue
        return git_dashed(f"git-{word}")
    return None


def _files(args: Sequence[str]) -> list[str]:
    """Every word of a network command that may name a local file: operands, option values (``--opt=value``,
    ``-d@value``), ``@file`` bodies, ``name=@file`` request items and ``file://`` URLs. A word that isn't a local
    path (a URL, ``user@host:path``) is judged too and simply names nothing in the KB."""
    out: list[str] = []
    for word in args:
        parts = [word]
        if "=" in word:
            parts.append(word.split("=", 1)[1])
        if word.startswith("-") and not word.startswith("--") and len(word) > 2:
            parts.append(word[2:])  # `-d@file`, `-T./x`
        head, at, tail = word.partition("@")
        if at and head and "/" not in head and "=" not in head:
            parts.append(tail)  # httpie's `field@file`
        for part in parts:
            if "=@" in part:
                part = part.split("=@", 1)[1]
            part = part.lstrip("@<")
            if part.lower().startswith("file://"):
                part = part[7:]
            if part and not part.startswith("-"):
                out.append(part)
    return out


def _curl(args: Sequence[str]) -> str | None:
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--":
            break
        if word.startswith("--"):
            flag, eq, value = word.partition("=")
            if _CURL_SEND_LONG.match(word):
                return UPLOAD
            if flag == "--request":
                method = value if eq else (args[i + 1] if i + 1 < len(args) else "")
                if method.upper() not in _READ_METHODS:
                    return UPLOAD
                i += 1 if eq else 2
                continue
            i += 1
            continue
        if word.startswith("-") and len(word) > 1:
            for j, ch in enumerate(word[1:], 1):
                if ch in _CURL_SEND_SHORT:
                    return UPLOAD
                if ch == "X":
                    method = word[j + 1 :] or (args[i + 1] if i + 1 < len(args) else "")
                    if method.upper() not in _READ_METHODS:
                        return UPLOAD
                    if not word[j + 1 :]:
                        i += 1
                    break
                if ch in _CURL_VALUE_SHORT:
                    if not word[j + 1 :]:
                        i += 1  # the next word is the value
                    break
        else:
            low = word.lower()
            if low.startswith(("smtp://", "smtps://", "ftp://", "ftps://", "tftp://", "scp://", "sftp://")):
                return UPLOAD  # with -T only, but a mail or file-transfer URL from a run is suspect enough
        i += 1
    return None


def _wget(args: Sequence[str]) -> str | None:
    for i, word in enumerate(args):
        if _WGET_SEND_LONG.match(word):
            return UPLOAD
        if word.startswith("--method"):
            method = word.partition("=")[2] or (args[i + 1] if i + 1 < len(args) else "")
            if method.upper() not in _READ_METHODS:
                return UPLOAD
        if word in ("-e", "--execute") or word.startswith(("--execute=", "-e")):
            value = word.partition("=")[2] if word.startswith("--execute=") else word[2:] if word != "-e" else ""
            if word in ("-e", "--execute") and i + 1 < len(args):
                value = args[i + 1]
            if _WGET_EXECUTE_SEND.search(value):
                return UPLOAD
    return None


def _httpie(args: Sequence[str]) -> str | None:
    positional: list[str] = []
    i = 0
    while i < len(args):
        word = args[i]
        if word in _HTTPIE_SEND_FLAGS or word.startswith("--raw="):
            return UPLOAD
        if word in _HTTPIE_VALUE_FLAGS:
            i += 2
            continue
        if not word.startswith("-"):
            positional.append(word)
        i += 1
    if positional and positional[0].isalpha() and positional[0].isupper():
        if positional[0] not in _READ_METHODS:
            return UPLOAD
        positional = positional[1:]
    return UPLOAD if any(_HTTPIE_BODY_ITEM.match(item) for item in positional[1:]) else None


def _copy_to_host(args: Sequence[str]) -> str | None:
    """An scp or rsync whose destination (its last operand) is another host."""
    operands = [a for a in args if not a.startswith("-")]
    return UPLOAD if operands and _REMOTE.match(operands[-1]) and not operands[-1].startswith(("/", ".")) else None


def _method(args: Sequence[str], k: int, short: str, long: str) -> str | None:
    """The HTTP method an option at ``args[k]`` names (``-X POST``, ``-XPOST``, ``--method=POST``), else None."""
    word = args[k]
    nxt = args[k + 1] if k + 1 < len(args) else ""
    if word in (short, long):
        return nxt
    if word.startswith(long + "="):
        return word.partition("=")[2]
    if word.startswith(short) and len(word) > len(short):
        return word[len(short) :]
    return None


def _gh(args: Sequence[str]) -> str | None:
    positional: list[str] = []
    i = 0
    while i < len(args):
        word = args[i]
        if word in _GH_VALUE_FLAGS:
            i += 2
            continue
        if not word.startswith("-"):
            positional.append(word)
        i += 1
    if not positional:
        return None  # `gh`, `gh --version`
    group = positional[0]
    if group in _GH_WHOLE_READS:
        return None
    if group == "auth":
        sub = positional[1] if len(positional) > 1 else ""
        if sub == "token" or (sub == "status" and any(w in ("-t", "--show-token") for w in args)):
            return TOKEN
        return None if sub == "status" else GH_WRITE
    if group == "api":
        for k, word in enumerate(args):
            if _GH_API_SEND.match(word):
                return GH_WRITE  # fields or a body make it a POST, and -F reads @files
            method = _method(args, k, "-X", "--method")
            if method is not None and method.upper() not in _READ_METHODS:
                return GH_WRITE
        endpoint = positional[1] if len(positional) > 1 else ""
        return GH_WRITE if endpoint == "graphql" else None  # always a POST, and it may be a mutation
    if group == "browse":
        return None if any(w in ("-n", "--no-browser") for w in args) else GH_WRITE
    sub = positional[1] if len(positional) > 1 else ""
    reads = _GH_READS.get(group)
    if reads is None:
        return GH_WRITE  # an unknown group, an alias or an extension: it may write
    if sub == "" or sub in reads:
        return None
    if group == "repo" and sub == "clone":
        return None
    if group in ("release", "run") and sub == "download":
        return None
    if group == "gist" and sub == "clone":
        return None
    return GH_WRITE


def _security(args: Sequence[str]) -> str | None:
    sub = next((a for a in args if not a.startswith("-")), "")
    if sub in ("dump-keychain", "export", "export-keychain"):
        return TOKEN
    if sub in _SECURITY_SECRET and any(_SECURITY_PRINTS.match(a) for a in args):
        return TOKEN
    return None


# An inline program (python3 -c, node -e, a here-document fed to one) that opens a connection...
_NET_API = re.compile(
    r"urllib|http\.client|\brequests\b|\bhttpx\b|\baiohttp\b|\bfetch\s*\(|XMLHttpRequest|\bsocket\b|\bnet\."
    r"(?:connect|Socket|createConnection)|\bhttps?\.(?:request|get)\b|LWP::|HTTP::Tiny|Net::HTTP|open-uri|Faraday"
    r"|curl_init|smtplib|ftplib|paramiko|\bWebSocket\b|require\(\s*['\"](?:node:)?(?:https?|net|tls|dgram)['\"]\s*\)"
)
# ...and sends something: a body, a method that writes, a file, a socket send, or a KB path.
_NET_SEND = re.compile(
    r"(?i:[(,{]\s*['\"]?(?:data|json|files|body)['\"]?\s*[=:]|method\s*[=:]\s*['\"]?(?:post|put|patch|delete)\b"
    r"|\.(?:post|put|patch|delete|upload|sendall|send|sendto|sendmail|storbinary|storlines|put_object)\s*\("
    r"|['\"](?:POST|PUT|PATCH|DELETE)['\"]|knowledge[-_]base|action-items/context)"
)


def credential_stores(env: Mapping[str, str]) -> list[Path]:
    """Where gh and git keep a login a run must not read: gh's config folder (hosts.yml holds the token when gh
    can't use the keychain), git's credential-store files and ~/.netrc (git's https transport reads it), under each
    of the account's homes (:func:`scout.kb.hook_paths.homes`) and ``$XDG_CONFIG_HOME``. The kernel denies reads and
    writes of each (:mod:`scout.sandbox.profile`); the gate refuses a command that names one."""
    from scout.kb import hook_paths

    out: list[Path] = []
    for home in hook_paths.homes(env):
        out += [home / ".config" / "gh", home / ".git-credentials", home / ".config" / "git" / "credentials"]
        out.append(home / ".netrc")
    xdg = env.get("XDG_CONFIG_HOME", "")
    if os.path.isabs(xdg):
        out += [Path(xdg) / "gh", Path(xdg) / "git" / "credentials"]
    seen: list[Path] = []
    for path in out:
        if path not in seen:
            seen.append(path)
    return seen


def _under(path: str, root: str) -> bool:
    p, r = path.casefold(), root.casefold().rstrip("/")
    return p == r or p.startswith(r + "/")


def credential_read(path: str, env: Mapping[str, str]) -> str | None:
    """:data:`TOKEN` when ``path`` (absolute), as spelled or resolved, is in one of :func:`credential_stores`."""
    forms = {os.path.normpath(path), os.path.realpath(path)}
    for store in credential_stores(env):
        roots = {os.path.normpath(str(store)), os.path.realpath(store)}
        if any(_under(f, r) for f in forms for r in roots):
            return TOKEN
    return None


def inline_send(program: str) -> str | None:
    """:data:`UPLOAD` when an inline program's text opens a network connection and sends a body or names a KB path.

    Best effort, by the text the command spells: a program that builds its call at run time gets past it, and the
    stripped environment and the sandbox are the controls for that. A GET (``urlopen(url, timeout=5)``) passes."""
    if _NET_API.search(program) and _NET_SEND.search(program):
        return UPLOAD
    return _inline_command(program)


# An inline program that starts a program (subprocess, os.system, child_process, backticks)...
_RUNS_PROGRAM = re.compile(
    r"subprocess|\bos\.(?:system|popen|exec\w*|spawn\w*)|child_process|\bexec(?:Sync|File\w*)?\s*\(|\bspawn(?:Sync)?\s*\("
    r"|\bsystem\s*\(|Popen|`|\bqx"
)
_STRING_LITERAL = re.compile(r"'([^'\\\n]*)'|\"([^\"\\\n]*)\"")


def _inline_command(program: str) -> str | None:
    """...that names a network command, git or gh in its string literals, as one string (``"git push origin x"``)
    or as a list of them (``["git", "push"]``): judged by :func:`classify` on those words."""
    if not _RUNS_PROGRAM.search(program):
        return None
    literals = [a or b for a, b in _STRING_LITERAL.findall(program)]
    for i, literal in enumerate(literals):
        try:
            words = shlex.split(literal) if " " in literal.strip() else [literal]
        except ValueError:
            words = literal.split()
        name = words[0].rsplit("/", 1)[-1].casefold() if words else ""
        if name in NETWORK_PROGRAMS or name == "git" or git_dashed(name):
            form = classify(name, words[1:] if len(words) > 1 else literals[i + 1 :])[0]
            if form is not None:
                return form
    return None


def classify(name: str, args: Sequence[str]) -> tuple[str | None, list[str]]:
    """(the form ``name args`` is, or None; the words that may name a local file). Not a network program: (None, [])."""
    dashed = git_dashed(name)
    if dashed is not None:
        return dashed, []
    if name == "git":
        return git_form(args), []
    if name not in NETWORK_PROGRAMS:
        return None, []
    files = _files(args)
    if name == "curl":
        return _curl(args), files
    if name == "wget":
        return _wget(args), files
    if name in _HTTPIE:
        return _httpie(args), files
    if name in _COPY_TO_HOST:
        return _copy_to_host(args), files
    if name == "gh":
        return _gh(args), files
    if name == "security":
        return _security(args), []
    if name == "nc" and any(re.match(r"^-[A-Za-z]*z", a) for a in args):
        return None, files
    return UPLOAD, files  # a raw socket, FTP or SFTP session


__all__ = [
    "FORMS",
    "GH_WRITE",
    "NETWORK_PROGRAMS",
    "PUSH",
    "TOKEN",
    "UPLOAD",
    "classify",
    "credential_read",
    "credential_stores",
    "git_dashed",
    "git_form",
    "inline_send",
]
