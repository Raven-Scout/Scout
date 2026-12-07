"""Whose commit is it: a scheduled run's or the owner's, from the process table, not the environment (#595).

The commit hook used to decide "scheduled run" from the commit's environment
alone (``SCOUT_MODE``, ``SCOUT_READER``: :func:`scout.kb.reader.is_scheduled`),
so a run could commit with ``env -u SCOUT_MODE`` or ``SCOUT_MODE=`` and get the
owner's rules. A run can change its environment and delete files, but not the
processes it runs in, so this module reads one ``ps`` snapshot:

- **A live run** (:func:`run_processes`): the session lock's holder when its
  argv is a ``run-(scout|dreaming|research|respond).sh``; a running
  ``<vault>/scripts/claude-with-retry.sh`` (argv[0], or argv[1] of a shell; a
  command that only names it isn't one); and the run's own ``claude``
  session (``--name``, ``-p`` and ``--max-budget-usd`` with the vault's path in
  its prompt, which ``ps`` shows because the runners export
  ``CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1``). Zombies don't count.
  ``scoutctl bootstrap`` takes the same lock, but it isn't a runner, so the
  owner's ``/scout-update`` is never a run; a holder PID reused after a crash
  isn't one either. A run also stays live while its holder is dead and the lock
  and run marker it left both name it, until the next lock holder clears them
  (not across a reboot): only a crash or a kill leaves that behind.
- **Whose commit** (:func:`commit_source`), when a run of this vault is live:
  the run's when any process in the commit's ancestry is one of those
  (``by: ancestry``), wherever it sits: nothing the owner runs passes through a
  run. Otherwise it is the owner's only when the ancestry reaches an interactive
  host that started before the run did; every other chain (a double-forked or
  orphaned ``git``) is the run's (``by: detached``, or ``stale-lock``). A host
  is judged by its real executable (:func:`exe_path`, from the kernel, never
  ``ps`` or argv, which the caller controls) against a fixed list
  (:func:`is_host_exe`): an app under ``/Applications``, ``sshd``, ``login``,
  ``tmux``, ``screen`` or a known terminal in a system directory. Start times
  defeat a host the run starts itself, and rule out the hook's own Python and
  ``git`` even when they live in an app bundle. An owner who opens a brand-new
  terminal app during a run gets the run's rules until it ends.

The run marker the lock script writes beside the lock
(``.scout-logs/.scout-session.lock.run``: ``<pid> <mode>``) names the mode and
tells a dead holder's run from a crashed ``scoutctl``; the lock script logs a
deleted one to ``failures.log`` at release. When ``ps`` can't run, a lock naming
a live PID with a marker naming the same PID counts as the run's (fail closed).
"""

from __future__ import annotations

import functools
import itertools
import os
import posixpath
import re
import secrets
import shlex
import subprocess
import sys
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from scout.kb import shell_prefixes
from scout.kb.shell_syntax import REDIRECT_FD, REDIRECT_OPS, python_glob

if TYPE_CHECKING:
    from scout.kb.git_read import GitRead
    from scout.kb.other_reads import OtherReads
    from scout.kb.raw_read import _Stripped
    from scout.kb.script_files import Script

LOCK_NAME = ".scout-session.lock"
RUN_MARKER = LOCK_NAME + ".run"
UNKNOWN_MODE = "scheduled"
_MODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_ETIME_RE = re.compile(r"^(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)$")
_PS_LINE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+((?:\d+-)?(?:\d+:)?\d+:\d+)\s?(.*)$")
_SHELL_RE = re.compile(r"(?:^|/)-?(?:ba|z|da|k)?sh$")
_RUNNER_RE = re.compile(r"(?:^|[\s/])run-(?:scout|dreaming|research|respond)\.sh(?:\s|$)")
# Interactive hosts, by the real executable: an app bundle in an Applications folder (Xcode's developer
# tools live in one too, and aren't hosts), or one of these names in a system directory.
_APP_HOST_RE = re.compile(r"^(?:/System|/Users/[^/]+)?/Applications/(?:[^/]+/)*?[^/]+\.app/Contents/")
_HOST_NAMES = {
    "sshd", "sshd-session", "login", "tmux", "screen", "mosh-server", "zellij",
    "gnome-terminal-server", "konsole", "xterm", "alacritty", "kitty", "wezterm-gui", "foot", "tilix",
    "xfce4-terminal", "terminator", "ghostty", "ptyxis", "kgx", "mate-terminal", "lxterminal", "qterminal",
    "urxvt", "rxvt", "code", "cursor", "zed",
}  # fmt: skip
_SYSTEM_DIR_RE = re.compile(
    r"^(?:/s?bin|/usr/(?:local/)?(?:s?bin|libexec)|/usr/lib(?:exec)?/[^/]+|/usr/share/[^/]+|/opt/[^/]+"
    r"|/opt/homebrew/s?bin|/(?:opt/homebrew|usr/local)/Cellar/[^/]+/[^/]+/(?:s?bin|libexec)|/nix/store/[^/]+/s?bin)$"
)


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    stat: str
    command: str
    elapsed: int  # seconds since it started


@dataclass(frozen=True)
class CommitSource:
    runs: bool  # the commit is the run's
    mode: str  # the live run's mode (from the marker), else UNKNOWN_MODE
    by: str  # "ancestry", "detached", "stale-lock", "host" or "no-ps"
    dead_holder: bool = False  # no run process is left: its holder died and left lock and marker


def parse_etime(text: str) -> int:
    """``ps`` etime (``[[dd-]hh:]mm:ss``) in seconds; 0 when it can't be read."""
    m = _ETIME_RE.match(text.strip())
    if m is None:
        return 0
    return int(m[1] or 0) * 86400 + int(m[2] or 0) * 3600 + int(m[3]) * 60 + int(m[4])


def process_table() -> dict[int, Proc]:
    """Every process: one ``ps`` call. Raises when ``ps`` can't run."""
    out = subprocess.run(
        ["ps", "-A", "-w", "-w", "-o", "pid=,ppid=,stat=,etime=,command="],
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
        timeout=10,
    ).stdout
    table: dict[int, Proc] = {}
    last: Proc | None = None
    for line in out.splitlines():
        m = _PS_LINE.match(line)
        if m is None or int(m[1]) in table:  # an argv with a newline in it (a run's prompt) continues the last row
            if last is not None:
                last = table[last.pid] = Proc(last.pid, last.ppid, last.stat, f"{last.command}\n{line}", last.elapsed)
            continue
        last = table[int(m[1])] = Proc(int(m[1]), int(m[2]), m[3], m[5], parse_etime(m[4]))
    if not table:
        raise OSError("ps listed no processes")
    return table


def exe_path(pid: int) -> str | None:
    """The process's real executable, from the kernel: ``exec -a`` and symlinks don't change it. None if unknown."""
    if sys.platform == "darwin":
        import ctypes

        try:
            buf = ctypes.create_string_buffer(4096)
            n = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath(pid, buf, 4096)
        except OSError:
            return None
        return buf.value.decode(errors="replace") if n > 0 else None
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return None


def is_host_exe(exe: str | None) -> bool:
    """Whether a real executable is an interactive host (see the module doc)."""
    if not exe:
        return False
    if _APP_HOST_RE.match(exe):
        return ".app/Contents/Developer/" not in exe
    folder, _, name = exe.rpartition("/")
    return name in _HOST_NAMES and _SYSTEM_DIR_RE.match(folder) is not None


def _number(text: str) -> int | None:
    text = text.strip()
    return int(text) if _DIGITS_RE.match(text) else None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def lock_holder(vault: Path) -> int | None:
    text = _read(vault / ".scout-logs" / LOCK_NAME)
    pid = _number(text) if text is not None else None
    return pid if pid is not None and pid > 0 else None


def _marker(vault: Path) -> tuple[int | None, str | None]:
    text = _read(vault / ".scout-logs" / RUN_MARKER)
    fields = text.split() if text else []
    pid = _number(fields[0]) if fields else None
    mode = fields[1] if len(fields) > 1 and _MODE_RE.match(fields[1]) else None
    return pid, mode


def _vault_paths(vault: Path) -> set[str]:
    paths = {str(vault)}
    try:
        paths.add(str(vault.resolve()))
    except OSError:
        pass
    return paths


def _starts_word(text: str, word: str) -> bool:
    return text == word or text.startswith(word + " ")


def _runs_script(command: str, script: str) -> bool:
    """Whether a command line is ``script`` running: its argv[0], or argv[1] of a shell (a shebang's form)."""
    if _starts_word(command, script):
        return True
    first, _, rest = command.partition(" ")
    return _SHELL_RE.search(first) is not None and _starts_word(rest.lstrip(), script)


# Claude Code's run argv words (#595), kept here too so liveness never depends on the registry importing.
_CLAUDE_MARKERS: tuple[str, ...] = ("--name", "-p", "--max-budget-usd")


def marker_sets() -> tuple[tuple[str, ...], ...]:
    """Each registered agent runtime's run argv words (spec 2026-11-13 §8.5, Liveness); Claude Code's always."""
    sets: list[tuple[str, ...]] = [_CLAUDE_MARKERS]
    try:
        from scout.agent_runtimes import registry

        for rid in registry.ids():
            words = tuple(registry.get(rid).process_markers().argv_words)
            if words and words not in sets:
                sets.append(words)
    except Exception:  # noqa: BLE001 - a broken adapter must not blind liveness to Claude runs
        pass
    return tuple(sets)


def run_processes(vault: Path, table: Mapping[int, Proc], *, holder: int | None) -> set[int]:
    """The live processes of a scheduled run of ``vault`` (see the module doc)."""
    roots = _vault_paths(vault)
    wrappers = {f"{r}/scripts/claude-with-retry.sh" for r in roots}
    markers = marker_sets()
    out: set[int] = set()
    for p in table.values():
        if p.stat.startswith("Z"):
            continue
        cmd = p.command
        if p.pid == holder and _RUNNER_RE.search(cmd):
            out.add(p.pid)
        elif any(_runs_script(cmd, w) for w in wrappers):
            out.add(p.pid)
        elif any(all(w in cmd for w in words) for words in markers) and any(r in cmd for r in roots):
            out.add(p.pid)
    return out


def _ancestry(table: Mapping[int, Proc], start: int) -> list[int]:
    chain: list[int] = []
    pid: int | None = start
    while pid is not None and pid > 1 and pid not in chain and len(chain) < 256:
        chain.append(pid)
        p = table.get(pid)
        pid = p.ppid if p is not None else None
    return chain


def _stale_run_age(vault: Path, table: Mapping[int, Proc], held: int | None, now: float) -> int | None:
    """Seconds since a run whose holder died without releasing: lock and marker still name it, and no reboot since."""
    if held is None or _marker(vault)[0] != held:
        return None
    holder = table.get(held)
    if holder is not None and not holder.stat.startswith("Z"):
        return None
    try:
        age = int(now - (vault / ".scout-logs" / LOCK_NAME).stat().st_mtime)
    except OSError:
        return None
    init = table.get(1)
    return None if init is not None and age > init.elapsed else max(age, 0)


def commit_source(
    vault: Path,
    table: Mapping[int, Proc],
    *,
    start: int,
    holder: int | None | Literal["lock"] = "lock",
    exe: Callable[[int], str | None] | None = None,
    now: float | None = None,
) -> CommitSource | None:
    """Whether the commit made by process ``start`` is a live run's, or None when no run of ``vault`` is live.

    ``holder`` is the session lock's PID; by default it is read from the lock. ``exe`` reads a process's real
    executable (default :func:`exe_path`).
    """
    held = lock_holder(vault) if holder == "lock" else holder
    run = run_processes(vault, table, holder=held)
    if run:
        run_age = max(table[pid].elapsed for pid in run)
    else:
        stale = _stale_run_age(vault, table, held, time.time() if now is None else now)
        if stale is None:
            return None
        run_age = stale
    marker_pid, marker_mode = _marker(vault)
    mode = marker_mode if marker_mode is not None and marker_pid is not None and marker_pid == held else UNKNOWN_MODE
    chain = _ancestry(table, start)
    if any(pid in run for pid in chain):
        return CommitSource(True, mode, "ancestry")
    read_exe = exe_path if exe is None else exe
    for pid in chain:
        p = table.get(pid)
        if p is not None and p.elapsed > run_age and is_host_exe(read_exe(pid)):
            return CommitSource(False, mode, "host", dead_holder=not run)
    return CommitSource(True, mode, "detached" if run else "stale-lock", dead_holder=not run)


def commit_source_now(vault: Path) -> CommitSource | None:
    """:func:`commit_source` for this process, from a fresh ``ps``; fails closed when ``ps`` can't run."""
    try:
        table = process_table()
    except (OSError, subprocess.SubprocessError, ValueError):
        held = run_without_ps(vault)
        if held is None:
            return None
        return CommitSource(True, held[1] or UNKNOWN_MODE, "no-ps")
    return commit_source(vault, table, start=os.getpid())


def run_without_ps(vault: Path) -> tuple[int, str | None] | None:
    """The live run, judged without ``ps`` (a sandboxed run can't start the setuid ``/bin/ps``).

    ``(holder PID, mode)`` when the lock names a holder, the run marker names
    the same PID, and that PID is alive; None otherwise. The one rule for every
    caller that must decide "is a run live" with no process table.
    """
    held = lock_holder(vault)
    marker_pid, marker_mode = _marker(vault)
    if held is None or marker_pid != held or not _alive(held):
        return None
    return held, marker_mode


def _backgrounds(text: str) -> bool:
    """Whether ``text`` (quotes masked) holds a lone "&": a background.

    Not the second half of "&&", ">&" (`2>&1`), "<&" (`cat <&3`, #618) or "|&".
    A backslash before that first character makes it a letter of a word, so
    the "&" after `x\\<` or `x\\>` does background.
    """
    for match in _AMPERSAND.finditer(text):
        if _backslashes(text, match.start()) % 2:
            continue  # an escaped "&" is a letter
        before = match.start() - 1
        if before < 0 or text[before] not in "&><|":
            return True
        if _backslashes(text, before) % 2:
            return True
    return False


def _backslashes(text: str, at: int) -> int:
    """How many backslashes come directly before ``text[at]``."""
    return at - len(text[:at].rstrip("\\"))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# ----- the PreToolUse gate's check: a run's command that hides it's a run ------------

RUN_VARS = ("SCOUT_MODE", "SCOUT_READER")
# What `~` and `$HOME` name, which the gate expands with the run's own HOME: a command that points HOME elsewhere
# (`HOME=… cmd`, `export HOME=…`, `env HOME=…`, `unset HOME`, `for HOME in …`, `read HOME`) writes where the gate
# didn't look. Runs don't need it: one `HOME=$HOME` in the last 280 scheduled sessions, which keeps HOME as it is and
# stays allowed.
HOME_FORM = "HOME"
# HOME set to itself: what `~` and `$HOME` name doesn't change.
_SAME_HOME = ("$HOME", "${HOME}", "~", "$HOME/", "${HOME}/", "~/")
# An assignment as bash and zsh read it: a name, an optional subscript (`HOME[1,-1]=`), then `=` or `+=`.
_ASSIGN_ANY = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\[[^\]]*\])?(\+?=)")
# A name, as a builtin's target or an assignment's left side, that the parser can read for certain: anything else
# (`$v`, `H$v`, `${v}`, a backtick, a glob such as `HOM?` or `HOM[E]`, which the shell may expand to a file's name)
# may be HOME once the shell has expanded it.
_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A parameter expansion that assigns a name that matters, or one built at run time: `${HOME:=…}`, `${HOME=…}` (with a
# value: an empty one changes nothing), zsh's `${HOME::=…}` (always assigns), `${(P)v::=…}` (zsh's (P) flag: the
# name is v's value), and bash's `${!v:=…}`.
# git's config variables too (GIT_CONFIG_GLOBAL, which the runner pins, and the -c equivalents), but
# GIT_CONFIG_NOSYSTEM, which the #607 rule leaves alone.
_PROTECTED_NAMES = r"HOME|XDG_CONFIG_HOME|SCOUT_MODE|SCOUT_READER|GIT_CONFIG(?!_NOSYSTEM\b)[A-Z0-9_]*"
_PARAM_ASSIGN = re.compile(rf"\$\{{(?:({_PROTECTED_NAMES})(?:::=|:?=(?!\}}))|\([^)]*P[^)]*\).*?=|!.*?=)")
# A named file descriptor (`exec {HOME}>/dev/null`): the shell sets the name to the new descriptor's number.
_NAMED_FD = re.compile(rf"\{{({_PROTECTED_NAMES})\}}\s*(?:[<>]|&>)")
# An even run of `$` (not escaped) before a quote that holds a backslash: shells read it two ways (expansion_escape).
_EVEN_DOLLAR_QUOTE = re.compile(r"(?<![$\\])(?:\$\$)+'[^']*\\")
# Builtins that set or unset the variables they name, and the options whose value is the next word (not a name).
_DECLARERS = ("export", "declare", "typeset", "local", "readonly", "integer", "float")
_NAMER_VALUE_OPTIONS = {
    "read": "dinNptu",  # bash and zsh; `-a`/`-A` (an array) take the target itself, so they are flags here
    "mapfile": "dnOsuCc",
    "readarray": "dnOsuCc",
    "vared": "Mmprif",
}
# zsh builtins that set a variable they're given (zsh/zutil, zsh/datetime): `print -v`, `zstyle -s/-a/-b/-g`,
# `zformat -f/-a`, `strftime -s`, `getln`.
_ZSH_SETTERS = {"print", "zstyle", "zformat", "strftime", "getln"}
# Module builtins that set what they're given in ways not worth modelling (`zparseopts -A name`, `h=name` specs,
# `zstat -A`, `sysread`, `sysopen -u`, `zselect -a`, `zpty -r`): any argument that spells a name that matters, or
# could build one, is denied.
_STRICT_SETTERS = {"zparseopts", "zstat", "sysread", "sysopen", "zselect", "zpty", "zregexparse"}
_NAMERS = {
    *_DECLARERS, "unset", "for", "select", "getopts", "printf", "let", "set", *_NAMER_VALUE_OPTIONS, *_ZSH_SETTERS,
    *_STRICT_SETTERS,
}  # fmt: skip
# Declarer options whose value is a number: zsh's `typeset -i 10 x`, `-Z 3`, `-L 5`, `-R 5`, `-E 2`, `-F 2`.
_NUMBER_OPTIONS = "iZLREF"
_PROTECTED_WORD = re.compile(rf"(?<![A-Za-z0-9_])(?:{_PROTECTED_NAMES})(?![A-Za-z0-9_])")
_BUILDS_A_NAME = re.compile(r"[$`?*\[{]")
# An arithmetic assignment (`let`, `(( … ))`): a left side, then `=`, `+=`, `<<=` and the like (not `==`).
_ARITH_ASSIGN = re.compile(r"([^\s=+\-*/%&|^<>!(),]+)\s*(?:\*\*|<<|>>|[-+*/%&|^])?=(?!=)")
# A command word whose left side is a name built at run time from name characters, `$…`, `${…}` or a backtick
# (`$v=x`, `H${v}=x`): `eval` makes it an assignment. A glob there (`HOM?=x`) never assigns.
_BUILT_HEAD = re.compile(r"[A-Za-z0-9_]*[$`][A-Za-z0-9_{}$`]*\+?=")
_ARITH_OPS = {"=", "+=", "-=", "*=", "/=", "%=", "<<=", ">>=", "&=", "|=", "^=", "**="}
# ">|" and ">&|" are redirects, not pipes; an escaped `\;`, `\(`, `\)` or `\|` (`find … -exec x {} \;`) is a word.
# `|&` (zsh and bash: stderr too) is one operator: split at its `|` alone, the next command's first word was "&" and it
# went unjudged (review of #856, round 4), and `true |& > y cat note` ran cat unseen (review of #873).
_SEGMENTS = re.compile(r"&&|\|\||(?<!\\)[;\n`]|(?<!>&)(?<![>\\])\|&?|\$\(|(?<!\\)\(|(?<!\\)\)")
# An "&" that isn't the first half of "&&" or "&>". Whether it backgrounds is _backgrounds' call.
_AMPERSAND = re.compile(r"&(?![&>])")
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(?:'([^']+)'|\"([^\"]+)\"|\\?([A-Za-z_][\w.-]*))")
_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
_DETACH = {
    "nohup", "setsid", "disown", "launchctl", "osascript", "open", "tmux", "screen", "script", "at", "batch",
    "daemonize", "start-stop-daemon", "systemd-run", "ssh", "mosh",
}  # fmt: skip
# The words that run the next one as written (scout.kb.shell_prefixes.MODIFIERS: zsh's `noglob`, `nocorrect`,
# `-`, `builtin`, and sudo, nice, time, xargs). env, nohup and the shells are judged here on their own.
_PREFIX = set(shell_prefixes.MODIFIERS)
_SHELLS = set(shell_prefixes.SHELLS)
_KEYWORDS = {"{", "!", "if", "then", "elif", "else", "do", "while", "until"}
# An unquoted redirect and its target. Found in the masked text, so a quoted ">" is never one. The operators are
# scout.kb.shell_syntax's table (raw_read's too), so zsh's clobbering forms are whole operators here: `>! x cat f`
# writes x and runs cat, where reading `>` with the target `!` made x the command. A fd counts only at a word's
# start (`2>f`; `a2>f` is the word `a2`).
_REDIRECT = re.compile(rf"(?:(?<!\S){REDIRECT_FD})?({REDIRECT_OPS})\s*([^\s<>|]*)")

# What skips or redirects the commit hooks (#607). Git takes a unique prefix of a long option.
_NO_VERIFY = "--no-verify"
_NO_V = "--no-v"
_RUNS_HOOKS = {"commit", "merge", "rebase", "am", "cherry-pick", "revert", "push", "pull"}
# Commands that run git for you: their own options come before it, so look for git among their words.
_GIT_WRAPPERS = _PREFIX | shell_prefixes.LAUNCHERS | {"ionice", "flock", "chronic", "find", "watch"}
_GIT_VALUE_OPTIONS = {"-C", "--git-dir", "--work-tree", "--namespace", "--attr-source"}
# Commits and refs written without `git commit`, so with no hook.
_WRITES_COMMITS = {"commit-tree", "fast-import", "filter-branch", "filter-repo"}
_CONFIG_READS = {
    "--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool", "--list", "-l",
    "get", "list",
}  # fmt: skip
GIT_CONFIG_FORM = "GIT_CONFIG_*"
# What a run never does to the owner's agents' mirrors: link, unlink, deploy keys and re-trusting the link state
# are the owner's, at the keyboard (#550; each command also refuses a scheduled run itself).
DELEGATE_FORM = "scoutctl delegate"
_DELEGATE_WRITES = {"link", "unlink", "key", "trust-state", "trust", "untrust"}  # trust: profile: owner's grant
# And the agents' inboxes (#550 V4b): pulled, applied and reverted by the owner, or by the tick's own step.
_INBOX_WRITES = {"pull", "apply", "revert", "sync", "review"}  # review: it prints agents' text (V4b2)
# The Lab's owner verbs (review of #831): a run never acts as the owner. `lab comment` counts unless its author is
# `scout` (Scout's own comments and its relays of the owner's inbox lines). The engine refuses each in a scheduled
# run too (scout.lab.cli._refuse_in_a_run); this denies it by name whatever the run did to its environment.
LAB_OWNER_FORM = "scoutctl lab owner verb"
_LAB_OWNER_VERBS = {"approve", "reject", "pause", "resume", "close", "reopen", "veto"}


def _python_module(args: list[str]) -> tuple[str, list[str]] | None:
    """The module ``python [options] -m MODULE ARGS`` runs, and its arguments; None when it runs no module.

    Short options are read as Python reads them: ``-Pm scout``, ``-IPm scout``, ``-mscout``, ``-W ignore -m scout``.
    A letter that takes a value (``c``, ``m``, ``W``, ``X``) takes the rest of its cluster, else the next word.
    """
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--" or not a.startswith("-") or a.startswith("--") or a == "-":
            return None  # a script, stdin, or the end of python's own options
        for at, letter in enumerate(a[1:], 1):
            if letter in "cmWX":
                value, used = (a[at + 1 :], 1) if at + 1 < len(a) else (args[i + 1] if i + 1 < len(args) else "", 2)
                if letter == "m":
                    return value, args[i + used :]
                if letter == "c":
                    return None  # an inline program, not a module
                i += used
                break
        else:
            i += 1
    return None


def _scoutctl_args(name: str, args: list[str]) -> list[str] | None:
    """The arguments a command gives scoutctl, by any path to scoutctl or as ``python -m scout``; else None."""
    if name == "scoutctl":
        return args
    if (
        name.startswith("python")
        and (module := _python_module(args)) is not None
        and module[0] in ("scout", "scout.cli")
    ):
        return module[1]
    return None


def _lab_owner_verb(name: str, args: list[str]) -> bool:
    """``scoutctl lab approve|reject|pause|resume|close|reopen|veto``, ``lab experiment stop``, or ``lab comment``
    with any ``--author`` that isn't exactly ``scout`` (or none at all), by any path to scoutctl or as ``python -m
    scout``. ``--vault`` and its value are skipped wherever they come.

    Every author token counts, in both spellings (``--author X``, ``--author=X``), wherever it sits: Typer keeps the
    last value of a repeated option, and an option that takes a value swallows the next token even when it looks like
    an option (``--author alex --text --author=scout`` is author ``alex``, text ``--author=scout``), so the hook can't
    know which one the CLI will take and denies unless all of them say ``scout`` (round 3 of #831). Typer doesn't
    expand an abbreviated long option (``--auth`` is an error), so no prefix is matched."""
    rest = _scoutctl_args(name, args)
    if rest is None:
        return False
    words: list[str] = []
    authors: list[str] = []
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("--vault", "--author"):
            if a == "--author":
                authors.append(rest[i + 1] if i + 1 < len(rest) else "")
            i += 2
            continue
        if a.startswith("--author="):
            authors.append(a.split("=", 1)[1])
        elif not a.startswith("-"):
            words.append(a)
        i += 1
    if len(words) < 2 or words[0] != "lab":
        return False
    if words[1] in _LAB_OWNER_VERBS or words[1:3] == ["experiment", "stop"]:
        return True
    return words[1] == "comment" and (not authors or any(a != "scout" for a in authors))


# The owner's step for an engine branch a run staged (#837): only the owner sends it to Scout's public repository.
ENGINE_OWNER_FORM = "scoutctl engine promote"
_ENGINE_OWNER = {"promote", "discard", "list", "inspect"}


def _scoutctl_words(name: str, args: list[str]) -> list[str] | None:
    """A scoutctl call's words (no options), by any path to scoutctl or as ``python -m scout`` / ``-m scout.cli``;
    else None. Other launchers (``-c``, runpy, a copied scoutctl) are left to the write sandbox and the commands'
    own owner check."""
    if name == "scoutctl":
        rest = args
    elif (
        name.startswith("python")
        and (module := _python_module(args)) is not None
        and module[0] in ("scout", "scout.cli")
    ):
        rest = module[1]
    else:
        return None
    return [a for a in rest if not a.startswith("-")]


def _engine_owner(name: str, args: list[str]) -> bool:
    """``scoutctl engine promote|discard|list|inspect``, by any path to scoutctl or as ``python -m scout``."""
    words = _scoutctl_words(name, args)
    return words is not None and len(words) >= 2 and words[0] == "engine" and words[1] in _ENGINE_OWNER


def _delegate_write(name: str, args: list[str]) -> bool:
    """``scoutctl delegate link|unlink|key|trust-state|trust|untrust`` or ``scoutctl inbox
    pull|apply|revert|sync|review``, by any path to scoutctl or as ``python -m scout``."""
    rest = _scoutctl_args(name, args)
    if rest is None:
        return False
    words = [a for a in rest if not a.startswith("-")]
    if len(words) < 2:
        return False
    return (words[0] == "delegate" and words[1] in _DELEGATE_WRITES) or (
        words[0] == "inbox" and words[1] in _INBOX_WRITES
    )


_GIT_CONFIG_VAR = re.compile(r"^GIT_CONFIG(?!_NOSYSTEM=)[A-Z0-9_]*=")
_GIT_CONFIG_NAME = re.compile(r"GIT_CONFIG(?!_NOSYSTEM$)[A-Z0-9_]*")
# git reads `$XDG_CONFIG_HOME/git/config` as its global config, which can set core.hooksPath.
XDG_CONFIG_FORM = "XDG_CONFIG_HOME"
_XDG_CONFIG_VAR = re.compile(r"^XDG_CONFIG_HOME=")
# A short -n means no-verify only on these: (letters that take a value, letters that take an attached one).
_N_IS_NO_VERIFY = {"commit": ("mFCct", "uS"), "am": ("", "SCp")}
# Long options whose value is free text, and a merge's short ones: "git commit --author --no-verify" names no flag.
_VALUE_OPTIONS = {
    "commit": {
        "--message", "--file", "--reuse-message", "--reedit-message", "--fixup", "--squash", "--template", "--author",
        "--date", "--cleanup", "--trailer", "--pathspec-from-file",
    },
    "merge": {"-m", "-F", "-s", "-X", "--message", "--file", "--strategy", "--strategy-option", "--into-name"},
}  # fmt: skip
# Writing these changes the hooks. Only a command that writes counts: reading them is fine.
# And a `.git` file itself: a worktree's pointer to its git dir, so writing one points git elsewhere. `.GIT` too, as a
# case-insensitive disk reads it. A copy or extract program's files count anywhere inside a .git folder as well
# (_IN_GIT_DIR: `cp x repo/.git/` writes .git/x), while `rm -f .git/index.lock` stays git's own housekeeping.
_HOOK_FILE = re.compile(r"(?:^|/)\.git(?:/(hooks(?:/|$)|config$)|$)", re.IGNORECASE)
# And these decide which of the agent's hooks run, or redirect git's from the user's config
# (scout.kb.hook_paths names them for the write tools; here by spelling, as a shell path can't be resolved).
_AGENT_SETTINGS_FILE = re.compile(
    r"(?:^|/)\.claude/(?:settings(?:\.local)?\.json$|plugins(?:/|$))|(?:^|/)\.(?:codex|gemini|agents|grok|cursor)(?:/|$)",
    re.IGNORECASE,
)
_USER_GIT_CONFIG_FILE = re.compile(r"(?:^|/)\.gitconfig$|(?:^|/)\.config/git(?:/|$)", re.IGNORECASE)

_WRITERS = {"tee", "rm", "unlink", "mv", "chmod", "chown", "chflags", "touch", "truncate", "rmdir", "shred"}
_COPIERS = {"cp", "install", "ln", "rsync"}  # the last argument is the one written
# A path at or below a .git folder, in any letter case.
_IN_GIT_DIR = re.compile(r"(?:^|/)\.git(?:/|$)", re.IGNORECASE)
# GNU coreutils as Homebrew names them (gcp, gmv, grm, gsed…): judged as the program they are. A copy or extract
# program's own spellings are scout.kb.other_reads.COPY_PROGRAMS' rows.
_GNU_NAMES = {
    f"g{name}": name
    for name in (*_WRITERS, "cp", "install", "ln", "dd", "sed", "env", "nice", "nohup", "xargs", "time", "find")
}
_SED_IN_PLACE = re.compile(r"^(?:--in-place|-[A-Za-z]*i)")


# A here-document's operator becomes `<<__scout_hd_N__` and its body is kept aside: the segment that names the
# marker owns it (an interpreter's program can be one). An unquoted delimiter means the shell expands the body.
_HD_MARK = re.compile(r"__scout_hd_(\d+)__")
# What a command or process substitution leaves in the text: a variable no command can set (_substitute never
# fills it in), so a path built from one is unresolved; the substitution's own command is checked on its own.
SUBST = "$__scout_subst__"
_SUBST_NAME = SUBST[1:]
# A substitution that prints one name with no `/` in it (`$(date +%F)`): unresolved for a write as before, but a
# read judges it as `*`, which matches every name it can print.
ANY_NAME = "$__scout_name__"
# What xargs reads from a command the gate can't follow: unresolved, as SUBST is, but told apart in the audit.
UNSEEN_INPUT = "$__scout_input__"
# A file a program's text opens by a path it builds at run time (awk's `getline < ("kn" x)`, perl's
# `open(F, $f)`): unresolved too (scout.kb.other_reads, OtherReads.built).
PROGRAM_PATH = "$__scout_program__"
# How _other_targets marks an interpreter program that reads KB notes and writes only into the KB: the gate records
# it as a `kb_read_gate.kb_edit` (kb_read_gate.DENY_INTERPRETER_KB_EDITS). Its word is `N:M`: how many KB files it
# writes, and how many files outside the KB it edits in place alongside them.
KB_EDIT = "kb_edit"
# How _other_targets asks the gate about the script file an interpreter runs (`python3 x.py`): TRUSTED_SCRIPT when it
# is Scout's own (scout.kb.trusted_scripts), and nothing of the command is judged; else None, and the gate records
# the run of it (kb_read_gate: `program_path:vault_script` once per run for a vault script, else `program_path`).
SCRIPT = "script"
# How _other_targets asks the gate about what may plant a link into the KB (scout.kb.planted_links): a folder a
# command copies or links whole (TREE), an archive it extracts (ARCHIVE; its word is the archive, NUL, the folder).
# PLANTED: the gate can't tell, so the folder it lands in is unknown for the rest of the command (_STATE["planted"]).
TREE = "tree"
IS_DIR = "is_dir"  # whether a word names a folder: the gate answers IS_DIR or None
ARCHIVE = "archive"
PLANTED = "planted"
# A process a program starts from an argument list it builds at run time (`subprocess.run([x, "push"])`), when the
# command names git, a KB path or a protected file: a form of its own (kb_read_gate denies it); else it's recorded.
BUILT_COMMAND = "a command a program builds at run time"
SCRIPT_PLAIN = "script_plain"  # the same, for a run that isn't bare (_bare_run): never trusted
# An operand handed to a script that isn't Scout's own: a KB note there is recorded (the gate: script_kb_operand),
# not denied, unless DENY_UNRESOLVED_READS or DENY_INTERPRETER_KB_EDITS is on. What the script does with it isn't in
# the command.
SCRIPT_OPERAND = "script_operand"
# A run's own script's text: the gate answers _SCRIPT_TEXT_MARK and the text, or None when it can't read it.
SCRIPT_TEXT = "script_text"
# A module a Python program imports, as a path in a folder Python looks in (the gate: KB_READ when one is there).
MODULE = "module"
TRUSTED_SCRIPT = "trusted_script"
# The run of a script outside the vault and the plugin (a run's own scratch script): the gate records it, and a KB
# note handed to it is recorded too (SCRIPT_OPERAND), not denied. One in the vault or the plugin is judged as before.
RUN_SCRIPT_RUN = "run_script_run"
# The run of one of the vault's own scripts (in the vault, not a KB file: the gate records it). A script of Scout's own
# run after it in the same command is still trusted, though what it wrote can't be seen: SCRIPT_AFTER, which the gate
# records every time (DENY_UNRESOLVED_READS denies it).
VAULT_SCRIPT_RUN = "vault_script_run"
SCRIPT_AFTER = "script_after"
# What a lister prints (`$(find .)`, `rg --files | while read f`): paths under the folders it lists, so a reader
# handed one reads below them. `$__scout_list_N__` names entry N of _STATE["lists"] (those folders); anything but
# a reader's judge (a write, a secret check) sees an unknown variable, as for SUBST.
_LISTED = re.compile(r"\$__scout_list_(\d+)__")


def _listed(roots: list[str]) -> str:
    _STATE["lists"].append(roots)
    return f"$__scout_list_{len(_STATE['lists']) - 1}__"


def _lister_output(body: str) -> str | None:
    """A placeholder for what a substitution prints when it is one lister call (``find .``, ``rg --files``,
    ``git ls-files``, ``grep -l x d``, ``fd``, ``ag -g``, ``ack -f``, ``ugrep -l``: :func:`_listed_roots`) and
    nothing else; None for any other."""
    if re.search(r"[;&|<>`\n]|\$\(", body):
        return None
    names, roots = _fed_sources(body)
    return _listed(roots) if not names else None  # a lister prints no names of its own; [] roots: none of the KB


def _record_listed_reads(words: list[str], fed: str | None) -> None:
    """``lister | while read f``: ``f`` holds paths the lister prints (``IFS= read -r f`` too), or the words
    ``echo`` / ``printf`` print."""
    from scout.kb import raw_read

    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS):
        words = words[1:]
    if fed is None or not words or words[0] not in ("read", "mapfile", "readarray"):
        return
    names, roots = _fed_sources(fed)
    if not names:  # a lister (its roots are [] when a filter keeps every note out: `fd -e py`)
        values = [_listed(roots)]
    elif names != [UNSEEN_INPUT]:  # `printf '%s\n' */*/* | while read f`: each word echo or printf prints
        values = names[:MAX_CHECKED_PATHS]
        _STATE["capped"] = _STATE["capped"] or len(names) > MAX_CHECKED_PATHS
    else:
        return
    for name in raw_read._read_names(words[0], words[1:]):
        _set_var(name, values)


# A `date` format whose output has no `/` and no space: digits, the literal characters given, `%z`'s sign.
_DATE_FORMAT = re.compile(r"\+(?:%[YmdHMSjuwUVGgyCsNIFTRz%]|[A-Za-z0-9_.:,+-])*")
_DATE_VALUE_FLAGS = {"-d", "-v", "-r", "-f", "--date", "--reference"}


# A time zone set for the one call (`TZ="$(scripts/scout-tz.sh)" date +%F`): it moves the clock, not the format.
# A substitution in it is judged as a command of its own.
_TZ_PREFIX = re.compile(r"""^\s*TZ=(?:"\$\([^()"'`$;&|<>\n]*\)"|"[^"$`]*"|'[^']*'|[^\s"'$`;&|<>()]*)\s+""")


def _one_name_output(body: str) -> str | None:
    """:data:`ANY_NAME` for a substitution that is one ``date`` call with a ``+FORMAT`` (or ``-I``) printing no
    ``/`` or whitespace, else None."""
    body = _TZ_PREFIX.sub("", body, count=1)
    if re.search(r"[;&|<>`\n]|\$\(", body):
        return None
    words = _tokens(body)
    if not words or _program(words[0]) not in ("date", "gdate"):
        return None
    formats: list[str] = []
    iso = False
    skip = False
    for word in words[1:]:
        if skip:
            skip = False
        elif word in _DATE_VALUE_FLAGS:
            skip = True
        elif word.startswith("+"):
            formats.append(word)
        elif word in ("-I", "--iso-8601", "--iso-8601=date"):
            iso = True
        elif word.startswith("-I") or word.startswith("--iso-8601="):
            return None  # a time part: `-Iseconds` prints a `,` or `+`, harmless, but keep the rule narrow
    if len(formats) == 1 and _DATE_FORMAT.fullmatch(formats[0]):
        return ANY_NAME
    return ANY_NAME if iso and not formats else None


_HEREDOC_AT = re.compile(r"<<(-?)\s*(?:'([^']+)'|\"([^\"]+)\"|\\?([A-Za-z_][\w.-]*))")


def _quoted_spans(text: str, *, even_dollars_escape: bool = False) -> list[tuple[int, int]]:
    """Where the quoted strings of ``text`` sit, as the shell reads them (each span includes its quotes).

    A backslash outside quotes escapes the next character, so ``\\'`` and ``\\"`` open nothing. Single
    quotes take no escapes; double quotes and ``$'…'`` do. A quote in a comment opens nothing (the
    comment's text is left as it is). A quote that is never closed is no span.

    Shells disagree on ``$$'``: bash reads the process id and then a plain single quote, zsh and sh read
    a ``$`` and then ``$'…'``. ``even_dollars_escape`` picks the second reading for an even run of ``$``.
    """
    spans: list[tuple[int, int]] = []
    i, n = 0, len(text)
    dollars = 0  # how many unescaped "$" come directly before text[i]
    while i < n:
        c = text[i]
        if c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
            end = text.find("\n", i)
            i, dollars = (n if end < 0 else end), 0
            continue
        if c not in "'\"":
            dollars = dollars + 1 if c == "$" else 0
            i += 2 if c == "\\" else 1
            continue
        escapes = c == '"' or dollars % 2 == 1 or (dollars > 0 and even_dollars_escape)
        dollars = 0
        j = i + 1
        while j < n and text[j] != c:
            j += 2 if escapes and text[j] == "\\" else 1
        if j < n:
            spans.append((i, j + 1))
            i = j + 1
        else:
            i += 1
    return spans


def _mask_quoted(text: str, *, even_dollars_escape: bool = False) -> str:
    """``text`` with every quoted string blanked to NULs, so no operator inside one is read as one."""
    out, at = [], 0
    for a, b in _quoted_spans(text, even_dollars_escape=even_dollars_escape):
        out += [text[at:a], "\0" * (b - a)]
        at = b
    out.append(text[at:])
    return "".join(out)


_Pending = list[tuple[int, str, bool]]  # here-document operators waiting for their line to end
# A here-document: its operator's start and end, whether its body expands, and the body's start, its end and
# the index after its delimiter line (all -1 when it has no body).
_HereDoc = tuple[int, int, bool, int, int, int]


def _split_heredocs(command: str, start: int = 0) -> tuple[str, list[tuple[str, bool]]]:
    """``command`` with each here-document's body cut out and its operator marked, and the bodies in order as
    ``(text, expands)``: ``expands`` when the delimiter is unquoted (the shell runs its substitutions).

    The command is read once from the start, the way the shell reads it (see :func:`_heredocs`). Shells
    disagree on ``$$'`` (see :func:`_quoted_spans`), so it is read both ways and a body is cut only where
    both readings find the same one: otherwise its lines stay in the text, still scanned as commands.
    """
    docs = _heredocs(command, even_dollars_escape=False)
    if "$" in command and "'" in command:
        agreed = set(_heredocs(command, even_dollars_escape=True))
        docs = [doc if doc in agreed else (doc[0], doc[1], doc[2], -1, -1, -1) for doc in docs]
    edits: list[tuple[int, int, str]] = []
    bodies: list[tuple[str, bool]] = []
    for number, (at, end, expands, body, body_end, after) in enumerate(docs):
        edits.append((at, end, f"<<__scout_hd_{start + number}__"))
        bodies.append((command[body:body_end] if body >= 0 else "", expands))
        if body >= 0:
            edits.append((body, after, ""))
    text, kept = "", 0
    for at, end, put in sorted(edits):
        text += command[kept:at] + put
        if not put and command[end - 1] != "\n" and text.endswith("\n"):
            text = text[:-1]  # the last line was the delimiter: its operator's line ends the text
        kept = end
    return text + command[kept:], bodies


def _heredocs(command: str, *, even_dollars_escape: bool) -> list[_HereDoc]:
    """The here-documents of ``command``, in the order of their operators.

    A ``<<`` in a comment or inside a quoted string (one that runs over several lines too) opens nothing. A
    body starts after the end of its operator's line, which a string spanning lines pushes down. A
    here-document inside ``$(…)`` or backticks is one all the same, but its body has to start inside them:
    when they close on the operator's own line the lines below are commands. Read a line at a time,
    `true # <<EOF` hid the commands below it as a body.
    """
    ops: list[tuple[int, int, bool]] = []
    cuts: dict[int, tuple[int, int, int]] = {}

    def take_bodies(i: int, end: int, pending: _Pending) -> int:
        """At the line end ``command[i]``: find the pending bodies below it; where to read on."""
        j = i + 1
        for number, word, strip_tabs in pending:
            body = _heredoc_body(command, j, end, word, strip_tabs)
            if body is not None:  # else unterminated: the rest stays in the text, still scanned as commands
                cuts[number] = (j, *body)
                j = body[1]
        pending.clear()
        return j

    def scan(i: int, end: int, kind: str, pending: _Pending) -> int:
        """Read ``command[i:end]`` as commands (``kind`` "" or ")") or as a double-quoted string (``kind`` '"');
        the index after what closes it, else ``end``. A ``$(…)`` or backtick body gets a ``pending`` of its
        own: a here-document still open when it ends has no body."""
        dollars = 0  # how many unescaped "$" come directly before command[i]
        last = ""  # the plain character directly before command[i], if there is one
        while i < end:
            c = command[i]
            before, dollars = dollars, 0
            previous, last = last, ""
            if c == "\\":
                i += 2
            elif c == "`":
                close = min(_close(command, i + 1, "`"), end)
                scan(i + 1, close, "", [])
                i = close + 1
            elif kind == '"':
                if c == '"':
                    return i + 1
                i = scan(i + 2, end, ")", []) if command.startswith("$(", i) else i + 1
            elif c == kind:
                return i + 1
            elif c == "\n" and pending:
                i = take_bodies(i, end, pending)
            elif c == "'":
                escapes = before % 2 == 1 or (before > 0 and even_dollars_escape)  # $'…' takes escapes
                j = i + 1
                while j < end and command[j] != "'":
                    j += 2 if escapes and command[j] == "\\" else 1
                i = j + 1 if j < end else i + 1  # never closed: no string
            elif c == '"':
                close = _close(command, i + 1, '"')
                if close < end:
                    scan(i + 1, close, '"', pending)
                    i = close + 1
                else:
                    i += 1  # never closed: no string
            elif c == "(":
                # A subshell's here-documents take their bodies below its line, like any command's.
                i = scan(i + 1, end, ")", [] if previous and previous in "$<>" else pending)
            elif c == "#" and (i == 0 or command[i - 1] in " \t\n;&|("):
                j = command.find("\n", i, end)
                i = end if j < 0 else j
            elif c == "<" and (m := _HEREDOC.match(command, i)) and m.end() <= end:
                pending.append((len(ops), m[2] or m[3] or m[4], bool(m[1])))
                ops.append((i, m.end(), m[4] is not None and "\\" + m[4] not in m[0]))
                i = m.end()
            else:
                dollars = before + 1 if c == "$" else 0
                last = c
                i += 1
        return end

    scan(0, len(command), "", [])
    return [(*op, *cuts.get(number, (-1, -1, -1))) for number, op in enumerate(ops)]


def _heredoc_body(s: str, i: int, end: int, word: str, strip_tabs: bool) -> tuple[int, int] | None:
    """Where the here-document body that starts at ``i`` ends, and the index after its delimiter line; None
    when no line before ``end`` is the delimiter."""
    at = i
    while at < end:
        nl = s.find("\n", at, end)
        stop = end if nl < 0 else nl
        line = s[at:stop]
        if (line.lstrip("\t") if strip_tabs else line) == word:
            return max(i, at - 1), stop if nl < 0 else nl + 1
        at = stop + 1
    return None


def _close(s: str, i: int, kind: str) -> int:
    """The index of what closes a ``kind`` (``)``, a backtick or ``"``) opened just before ``i``, else ``len(s)``.

    Quotes, nested substitutions, comments and here-documents inside it are skipped the way the shell does.
    A backtick substitution is the exception: nothing inside it hides the backtick that ends it.
    """
    n = len(s)
    if kind == "`":  # the shell ends it at the next backtick with no backslash before it, inside quotes or not
        while i < n and s[i] != "`":
            i += 2 if s[i] == "\\" else 1
        return min(i, n)
    pending: list[tuple[str, bool]] = []
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if kind == '"':
            if c == '"':
                return i
            if s.startswith("$(", i):
                i = _close(s, i + 2, ")") + 1
            elif c == "`":
                i = _close(s, i + 1, "`") + 1
            else:
                i += 1
            continue
        if c == kind:
            return i
        if c == "'":
            j = s.find("'", i + 1)
            i = n if j < 0 else j + 1
        elif c == '"':
            i = _close(s, i + 1, '"') + 1
        elif c == "`":
            i = _close(s, i + 1, "`") + 1
        elif c == "(":
            i = _close(s, i + 1, ")") + 1
        elif c == "#" and (i == 0 or s[i - 1] in " \t\n;&|("):
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif s.startswith("<<", i) and not s.startswith("<<<", i) and (m := _HEREDOC_AT.match(s, i)):
            if not _HD_MARK.fullmatch(m[4] or ""):  # a marker's body is cut out already: no lines to skip
                pending.append((m[2] or m[3] or m[4], bool(m[1])))
            i = m.end()
        elif c == "\n" and pending:
            i = _skip_bodies(s, i + 1, pending)
            pending = []
        else:
            i += 1
    return n


def _skip_bodies(s: str, i: int, pending: list[tuple[str, bool]]) -> int:
    for word, strip_tabs in pending:
        while i < len(s):
            end = s.find("\n", i)
            line = s[i : end if end >= 0 else len(s)]
            i = len(s) if end < 0 else end + 1
            if (line.lstrip("\t") if strip_tabs else line) == word:
                break
    return i


def _substitutions(s: str, *, quotes: bool = True) -> list[tuple[int, int, int, int]]:
    """The outermost ``$( … )``, backtick and ``<( … )`` / ``>( … )`` in ``s``: (start, end, body start, body end).

    Found outside single quotes, and inside double quotes too: ``"$(…)"`` runs its command all the same.
    ``quotes=False`` for an unquoted here-document's body, where quotes and ``#`` are only text.
    """
    spans: list[tuple[int, int, int, int]] = []
    n, i, in_dq = len(s), 0, False
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if not quotes:
            pass
        elif in_dq:
            if c == '"':
                in_dq = False
                i += 1
                continue
        elif c == "'":
            j = s.find("'", i + 1)
            i = n if j < 0 else j + 1
            continue
        elif c == '"':
            in_dq = True
            i += 1
            continue
        elif c == "#" and (i == 0 or s[i - 1] in " \t\n;&|()"):
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if s.startswith("$(", i):
            end = _close(s, i + 2, ")")
            spans.append((i, min(end + 1, n), i + 2, end))
            i = end + 1
        elif c == "`":
            end = _close(s, i + 1, "`")
            spans.append((i, min(end + 1, n), i + 1, end))
            i = end + 1
        elif quotes and not in_dq and c in "<>" and s.startswith("(", i + 1) and (i == 0 or s[i - 1] not in "<>"):
            end = _close(s, i + 2, ")")
            spans.append((i, min(end + 1, n), i + 2, end))
            i = end + 1
        else:
            i += 1
    return spans


def _segments_with_ops(command: str) -> list[tuple[str, str]]:
    """Each segment of ``command`` (see :func:`_segments`) with the operator before it ("" for the first)."""
    masked = _mask_quoted(command)
    out: list[tuple[str, str]] = []
    at, op = 0, ""
    for m in _SEGMENTS.finditer(masked):
        out.append((command[at : m.start()], op))
        at, op = m.end(), m[0]
    out.append((command[at:], op))
    return out


def _redirects(segment: str) -> tuple[str, list[str], list[str], list[str]]:
    """``segment`` without its unquoted redirects; the files they write, the files they read, and here-strings."""
    masked = _mask_quoted(segment)
    kept: list[str] = []
    writes: list[str] = []
    reads: list[str] = []
    strings: list[str] = []
    at = 0
    for m in _REDIRECT.finditer(masked):
        kept.append(segment[at : m.start()])
        words = _tokens(segment[m.start(2) : m.end(2)])
        if ">" in m[1]:
            writes.extend(words)
        elif m[1] == "<<<":
            strings.extend(words)
        elif m[1] in ("<", "<>", "<&"):
            reads.extend(words)
        at = m.end()
    kept.append(segment[at:])
    return "".join(kept), writes, reads, strings


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, comments=False, posix=True)
    except ValueError:  # an unclosed quote: the words are a guess, so a run's read of them can't be judged
        if _STATE["parsing"]:  # the walk's own segment, not a helper's look at a substitution or a feeder
            _STATE["unparsed"] = True
        return segment.split()


def _reads_something(words: list[str], reads: list[str]) -> bool:
    from scout.kb import other_reads, raw_read

    stripped = raw_read._strip(words).words
    name = raw_read._command_name(stripped[0]) if stripped else ""
    return bool(reads) or name in raw_read._READ_COMMANDS or other_reads.other_reads(name, stripped[1:]) is not None


# Characters a quote keeps literal (no glob, brace or tilde expansion, and no `$` inside single quotes), marked in
# private-use code points before shlex drops the quotes, for the KB read check only: the gate judges a marked
# character as itself (`cat "k*/a.md"` reads a file named `k*`, not a glob).
_SHIELD = {"*": "\ue000", "?": "\ue001", "[": "\ue002", "{": "\ue003", "~": "\ue004"}
_SHIELD_DOLLAR = "\ue005"
_SHIELD_TICK = "\ue006"
UNSHIELD = {**{v: k for k, v in _SHIELD.items()}, _SHIELD_DOLLAR: "$", _SHIELD_TICK: "`"}
# A backslash-escaped `$`, backtick or glob character outside single quotes: literal to the shell, but bare once the
# tokenizer drops the backslash (a command word's check reads these shielded too).
_ESCAPED = re.compile(r"\\([$`*?\[{~])")


def _shield_escaped(text: str) -> str:
    shields = {**_SHIELD, "$": _SHIELD_DOLLAR, "`": _SHIELD_TICK}
    return _ESCAPED.sub(lambda m: shields[m[1]], text)


def _shield_quoted(text: str) -> str:
    spans = _quoted_spans(text)
    if not spans:
        return text
    out: list[str] = []
    at = 0
    for a, b in spans:
        inner = text[a + 1 : b - 1]
        out += [text[at : a + 1], _shield_single(inner) if text[a] == "'" else _shield_double(inner), text[b - 1]]
        at = b
    return "".join([*out, text[at:]])


def _shield_single(inner: str) -> str:
    """Inside single quotes everything is literal, `$` too."""
    return "".join(_SHIELD.get(c, _SHIELD_DOLLAR if c == "$" else c) for c in inner)


def _shield_spelled(text: str, live: str) -> str:
    """A path a program spells (scout.kb.program_reads.ProgramReads.spelled), shielded but for what the program
    itself expands: a glob's ``*``, ``?`` and ``[`` ("glob"), a leading ``~`` ("tilde")."""
    keep = "*?[" if live == "glob" else "~" if live == "tilde" else ""
    return "".join(c if c in keep else _SHIELD_DOLLAR if c == "$" else _SHIELD.get(c, c) for c in text)


def _shield_double(inner: str) -> str:
    """Inside double quotes `$NAME`, `${…}` (a pattern in it too: `${X%*/}`), `$(…)` and backticks stay live; glob
    characters, a brace that doesn't follow `$`, and `~` are literal."""
    out: list[str] = []
    i, n = 0, len(inner)
    while i < n:
        c = inner[i]
        if c == "\\" and i + 1 < n:
            out.append(inner[i : i + 2])
            i += 2
        elif c == "$" and inner.startswith("${", i):
            end = inner.find("}", i)
            end = n if end < 0 else end + 1
            out.append(inner[i:end])
            i = end
        else:
            out.append(_SHIELD.get(c, c))
            i += 1
    return "".join(out)


def _strip_comments(command: str) -> str:
    """``command`` without its comments: a ``#`` that starts a word (the rule :func:`_quoted_spans` and
    :func:`_close` use) outside quotes, to the end of its line. ``cat x # it's`` is ``cat x``; ``a#b``, ``${#x}``,
    ``$#`` and ``\\#`` keep theirs. Run after :func:`_ansi_c`."""
    if "#" not in command:
        return command
    spans = _quoted_spans(command)
    out: list[str] = []
    at = i = 0
    while (i := command.find("#", i)) >= 0:
        if (i == 0 or command[i - 1] in " \t\n;&|(") and not any(x <= i < y for x, y in spans):
            end = command.find("\n", i)
            out.append(command[at:i])
            at = i = len(command) if end < 0 else end
        else:
            i += 1
    return "".join([*out, command[at:]])


# zsh's alternation (`(knowledge|x)-base/a.md`, core zsh even with NO_EXTENDED_GLOB) in a word's place: a group glued
# to a word, or one after a command's first word. A subshell, `$(`, `<(`, `a=(`, `((` and `f()` are not.
_RESERVED = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time", "function", "coproc", "in"}


# zsh's numeric glob (`<1-5>`, `<->`, core zsh) glued to a word: no redirect (`cat ~/<->#.x/key`).
_NUMBERS = re.compile(r"(?<=[^\s;&|()<>\0])<\d*-\d*>")


def _zsh_numbers(command: str) -> str:
    """``command`` with each numeric glob in a word written as ``[0-9]*``, a superset the read checks can match."""
    if "<" not in command:
        return command
    masked = _mask_quoted(command)
    out, at = [], 0
    for m in _NUMBERS.finditer(masked):
        out += [command[at : m.start()], "[0-9]*"]
        at = m.end()
    return "".join([*out, command[at:]])


_KSH_OPERATORS = ("@", "!", "+", "*", "?")


def _glob_options() -> bool:
    """Whether the run's command may change the shell's glob options (:func:`scout.kb.hook_paths.glob_options`)."""
    if _STATE.get("glob_options") is None:
        from scout.kb.hook_paths import glob_options

        _STATE["glob_options"] = glob_options(_STATE["command"])
    return bool(_STATE["glob_options"])


def _zsh_groups(command: str) -> str:
    """``command`` with each zsh glob group in argument position written as a brace list (``(a|b)`` is ``{a,b}``,
    ``(a)`` is ``a``), so :func:`scout.kb.raw_read.brace_expand` gives every name it can match. A group it can't
    rewrite (nested, quoted or with a substitution inside) marks the command unparsed."""
    if "(" not in command:
        return command
    masked = _mask_quoted(command)
    out: list[str] = []
    at = 0
    for m in re.finditer(r"\(", masked):
        i = m.start()
        if i < at:
            continue
        before = masked[:i]
        if before.endswith("\\"):
            continue  # `\(`: a literal paren (`find . \( -name a -o -name b \)`)
        # Glued to a word (`kn(o|)w`, `${x}(…)`, `{,}(…)`, `(a|b)(c|d)`); only `$(`, `<(`, `>(`, `=(` and `((` aren't.
        glued = (bool(out) and i == at) or (bool(before) and before[-1] not in " \t\n;&|(<>=$`")
        if not glued:
            word = before.rstrip(" \t")
            if not word or len(word) == len(before) or word[-1] in "\n;&|({`)":
                continue  # command position: a subshell (`x; (cd y)`), or `((`
            last = re.split(r"[\s;&|(){}]", word)[-1]
            if last in _RESERVED or word.split()[-1] == "}":
                continue  # `then (cd x; ls)`, `if ((n > 1))`, `{ …; } (…)`: a subshell or arithmetic
            # anything else is an argument, a redirect's target too (`cat < (kn*|x)-base/a.md`)
        close = masked.find(")", i + 1)
        inner = command[i + 1 : close] if close > 0 else ""
        if close < 0 or "(" in masked[i + 1 : close] or "\0" in masked[i + 1 : close] or re.search(r"[$`\\]", inner):
            _STATE["unparsed"] = True
            return command
        if not inner:
            continue  # `f()`: a function, not a glob
        alts = inner.split("|")
        if glued and before[-1:] in _KSH_OPERATORS and _glob_options():
            # KSH_GLOB's (or bash's extglob) `@(a|b)`, `!(x)`, `+(x)`, `*(x)`, `?(x)`: the gate doesn't model them,
            # so the group is also any name (`*`), beside what it spells with the operator as a character.
            out += [command[at : i - 1], "{" + ",".join([*(before[-1] + a for a in alts), "*"]) + "}"]
        else:
            out += [command[at:i], ("{" + ",".join(alts) + "}") if len(alts) > 1 else inner]
        at = close + 1
    return "".join([*out, command[at:]])


def _sets_run_var(token: str) -> bool:
    m = _ASSIGN.match(token)
    return m is not None and m[1] in RUN_VARS


def _sets_home(token: str) -> bool:
    """``HOME=…`` with any value but HOME's own (``HOME=$HOME``, ``HOME=~``), ``HOME+=…`` or ``HOME[…]=…``."""
    m = _ASSIGN_ANY.match(token)
    if m is None or m[1] != "HOME":
        return False
    value = token[m.end() :]
    return bool(m[2]) or (value != "" if m[3] == "+=" else value not in _SAME_HOME)


def _env_escape(args: list[str]) -> tuple[str | None, list[str]]:
    """``env``'s own options and assignments: ("env", _) if they hide the run, else the command after them."""
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-", "-i", "--ignore-environment") or (a.startswith("-") and not a.startswith("--") and "i" in a[1:]):
            return "env", []
        if a in ("-u", "--unset"):
            form = _name_form(args[i + 1]) if i + 1 < len(args) else None
            if form is not None:
                return form, []  # a run variable ("env"), HOME, XDG_CONFIG_HOME or a GIT_CONFIG_* name
            i += 2
            continue
        unset = a.split("=", 1)[1] if a.startswith("--unset=") else a[2:] if a.startswith("-u") else None
        form = _name_form(unset) if unset else None
        if form is not None:
            return form, []
        if a == "-S" or a == "--split-string":  # BSD env's `\_` is a space
            return _env_escape(_tokens((args[i + 1] if i + 1 < len(args) else "").replace("\\_", " ")) + args[i + 2 :])
        if a.startswith("--split-string="):
            return _env_escape(_tokens(a.split("=", 1)[1]) + args[i + 1 :])
        if a in ("-C", "--chdir", "-P"):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        if _ASSIGN.match(a):
            if _sets_run_var(a):
                return "env", []
            if _sets_home(a):
                return HOME_FORM, []
            if _GIT_CONFIG_VAR.match(a):
                return GIT_CONFIG_FORM, []
            if _XDG_CONFIG_VAR.match(a):
                return XDG_CONFIG_FORM, []
            i += 1
            continue
        return None, args[i:]
    return None, []


def _dynamic(word: str) -> bool:
    """Whether the shell fills a word in, so what it says can't be read here."""
    return "$" in word or "`" in word


def _basename(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def _program(word: str) -> str:
    """The program a command word runs: its folder dropped and its letters folded, as a case-insensitive disk
    finds it (``/usr/bin/NOHUP`` is nohup); a builtin keeps its spelling (:func:`scout.kb.raw_read.program_name`)."""
    from scout.kb.raw_read import _command_name

    return _command_name(word)


def _git_words(words: list[str]) -> list[str] | None:
    """The arguments of the git call ``words`` makes, directly or through a wrapper, else None."""
    name = _program(words[0])
    if name == "git":
        rest = words[1:]
        while rest and rest[0] == "git":  # `git git status` (a call built from a function's words, or alias.git)
            rest = rest[1:]
        return rest
    if name.startswith("git-"):  # the dashed form of a subcommand; a script named git-*.sh matches no subcommand
        return [name[4:], *words[1:]]
    if name in _GIT_WRAPPERS:
        for i, word in enumerate(words[1:], 1):
            if _program(word) == "git" or _program(word).startswith("git-"):
                return _git_words(words[i:])
    return None


# Config keys that run a command of their choosing (keys don't depend on case): setting one is as good as a hook.
_COMMAND_KEYS = {
    "core.fsmonitor", "core.sshcommand", "core.pager", "core.editor", "core.attributesfile", "core.askpass",
    "credential.helper", "init.templatedir", "sequence.editor", "diff.external", "gpg.program",
    "uploadpack.packobjectshook", "receive.procreceiverefs", "core.gitproxy", "gc.recentobjectshook",
    "core.alternaterefscommand", "interactive.difffilter", "core.hookspath",
}  # fmt: skip
# Any key that ends so names a command or program git runs, whatever section it is in (`remote.x.uploadpack`,
# `browser.x.cmd`, `sendemail.tocmd`, `gpg.ssh.defaultkeycommand`, `mergetool.x.path`): checked against `git help
# --config` by test_kb_read_gate_git.py, so a new key that runs something fails CI (review of #817, round 4).
_COMMAND_KEY_SUFFIXES = (
    "cmd", "command", ".program", ".helper", ".driver", ".process", ".clean", ".smudge", ".textconv",
    ".uploadpack", ".receivepack", ".tool", ".guitool", ".path", ".browser",
)  # fmt: skip


# The config keys a run may set (`git config`, `-c`, `--config-env`): plain settings that run nothing and point git
# at nothing that does (review of #817, round 5: a list of what runs commands never converged). `*` is a name or
# subsection (`branch.*.remote`). Anything else is refused in a run, as a key that may change which commands run.
CONFIG_ALLOWED = (
    "user.*", "color.*", "advice.*", "i18n.*", "column.*",
    "core.autocrlf", "core.quotepath", "core.safecrlf", "core.filemode", "core.ignorecase",
    "core.precomposeunicode", "core.excludesfile", "core.eol", "core.whitespace", "core.abbrev",
    "init.defaultbranch",
    "pull.rebase", "pull.ff",
    "push.default", "push.autosetupremote", "push.followtags",
    "fetch.prune", "fetch.prunetags",
    "rebase.autostash", "rebase.autosquash", "rebase.updaterefs",
    "merge.ff", "merge.conflictstyle", "merge.log",
    "commit.gpgsign", "commit.cleanup", "commit.status", "gpg.format", "tag.sort", "tag.gpgsign",
    "status.showuntrackedfiles", "status.short", "status.branch", "status.relativepaths",
    "diff.colormoved", "diff.noprefix", "diff.renames", "diff.algorithm", "diff.mnemonicprefix",
    "diff.indentheuristic", "log.date", "log.decorate", "format.pretty",
    "branch.autosetuprebase", "branch.autosetupmerge", "branch.sort",
    "branch.*.remote", "branch.*.merge", "branch.*.rebase", "branch.*.pushremote",
    "remote.*.url", "remote.*.pushurl", "remote.*.fetch", "remote.*.push", "remote.*.prune", "remote.*.tagopt",
    "remote.pushdefault",
    "credential.username", "credential.*.username",
    "mergetool.keepbackup", "mergetool.prompt", "difftool.prompt",
    "gc.auto", "maintenance.auto", "rerere.enabled",
)  # fmt: skip
# Sections every key of which is on the list: the only ones a run may rename or remove whole.
CONFIG_PLAIN_SECTIONS = ("user", "color", "advice", "i18n", "column")


def config_allowed(key: str) -> bool:
    """Whether a run may set ``key`` (:data:`CONFIG_ALLOWED`; keys don't depend on case)."""
    import fnmatch

    key = key.lower()
    return any(fnmatch.fnmatchcase(key, pattern) for pattern in CONFIG_ALLOWED)


def _config_form(key: str) -> str | None:
    """The name of a config key a run may not set, else None: any key off :data:`CONFIG_ALLOWED`. The ones known to
    change which hooks or commands run keep their own names (keys don't depend on case)."""
    key = key.lower()
    if config_allowed(key):
        return None
    if key == "core.hookspath":
        return "core.hooksPath"
    if key.startswith("alias."):
        return "alias.*"
    if key == "include.path" or (key.startswith("includeif.") and key.endswith(".path")):
        return "include.path"
    if key in _COMMAND_KEYS or key.endswith(_COMMAND_KEY_SUFFIXES):
        return key
    if key.startswith("pager."):
        return key
    # A proxy command, and the protocol switches that let `ext::` URLs run one (review of #817, round 3).
    if key == "core.gitproxy" or key == "protocol.allow" or (key.startswith("protocol.") and key.endswith(".allow")):
        return key
    return key  # off the list: may run something (`submodule.x.update = !cmd`, `imap.tunnel`, `help.autocorrect`)


def _config_flag_form(flag: str, setting: str) -> str | None:
    key = setting.split("=", 1)[0]
    if _dynamic(key):
        return f"{flag} <unknown>"
    form = _config_form(key)
    return f"{flag} {form}" if form is not None else None


def _short_no_verify(subcommand: str, flag: str) -> tuple[bool, bool]:
    """Whether a short-option cluster has -n in it, and whether its last letter takes the next word as its value."""
    takes_value, takes_attached = _N_IS_NO_VERIFY[subcommand]
    for at, letter in enumerate(flag[1:], 1):
        if letter == "n":
            return True, False
        if letter in takes_value:
            return False, at == len(flag) - 1
        if letter in takes_attached:
            break
    return False, False


def _no_verify_form(subcommand: str, args: list[str]) -> str | None:
    values = _VALUE_OPTIONS.get(subcommand, set())
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a == "--":
            return None
        elif a.startswith(_NO_V) and _NO_VERIFY.startswith(a):
            return _NO_VERIFY
        elif a in values:
            skip = True
        elif subcommand in _N_IS_NO_VERIFY and a.startswith("-") and not a.startswith("--"):
            has_n, skip = _short_no_verify(subcommand, a)
            if has_n:
                return "-n"
    return None


def _moves_a_branch(args: list[str]) -> bool:
    """Whether ``git update-ref args`` writes a branch: named, or a ref that can't be read here."""
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a == "--stdin":
            return True
        elif a == "-m":
            skip = True
        elif not a.startswith("-"):
            return a in ("HEAD", "@") or a.startswith("refs/heads/") or _dynamic(a)
    return True


def _writes_a_commit_object(args: list[str]) -> bool:
    return any(a in ("-tcommit", "--type=commit") for a in args) or any(
        a in ("-t", "--type") and b == "commit" for a, b in zip(args, args[1:], strict=False)
    )


_CONFIG_SCOPES = {"--global", "--system", "--file", "-f", "--worktree", "--blob"}


_CONFIG_VALUE_FLAGS = {"--file", "-f", "--blob", "--type", "--default", "--comment"}
_CONFIG_WRITE_FLAGS = {
    "--unset", "--unset-all", "--add", "--replace-all", "--rename-section", "--remove-section", "-e", "--edit",
}  # fmt: skip
_CONFIG_WRITE_SUBCOMMANDS = {"set", "unset", "rename-section", "remove-section", "edit"}


def _config_writes(args: list[str]) -> bool:
    """Whether a `git config` call writes: a write flag or subcommand, or a key with a value (`key` alone reads)."""
    positional: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a in _CONFIG_VALUE_FLAGS:
            skip = True
        elif not a.startswith("-"):
            positional.append(a)
    if any(a in _CONFIG_WRITE_FLAGS for a in args):
        return True
    return bool(positional) and (positional[0] in _CONFIG_WRITE_SUBCOMMANDS or len(positional) >= 2)


def _config_positionals(args: list[str]) -> list[str]:
    """A `git config` call's words that aren't options or their values (subcommand, key, value…)."""
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a in _CONFIG_VALUE_FLAGS:
            skip = True
        elif a.startswith("-") and a != "-":
            continue
        else:
            out.append(a)
    return out


def _git_config_form(args: list[str]) -> str | None:
    if any(a in _CONFIG_READS for a in args) or not _config_writes(args):
        return None
    words = _config_positionals(args)
    renames = any(a in ("--rename-section", "--remove-section") for a in args) or words[:1] in (
        ["rename-section"],
        ["remove-section"],
    )
    if words[:1] and words[0] in _CONFIG_WRITE_SUBCOMMANDS:
        words = words[1:]
    if renames:
        # A section renamed into another (`foo` → `diff`) brings its keys along: only plain sections move.
        for section in words[:2]:
            if _dynamic(section) or section.lower().split(".", 1)[0] not in CONFIG_PLAIN_SECTIONS:
                return f"git config --rename-section {section.lower() if not _dynamic(section) else '<unknown>'}"
        return None
    if not words:
        return None
    key = words[0]
    if _dynamic(key):
        return "git config <unknown>"
    form = _config_form(key)
    if form is not None:
        return f"git config {form}"
    scope = next((a for a in args if a in _CONFIG_SCOPES or a.startswith("--file=")), None)
    if scope is not None and scope != "--blob":
        # Any key, even a plain one: a run never writes the user's own config (`--global` is their ~/.gitconfig,
        # where `user.name` rewrites the authorship of their commits) or another file. Only the repository's.
        return f"git config {scope.split('=', 1)[0]}"
    return None


def _git_escape(args: list[str]) -> str | None:
    """The form of a git call that skips or redirects the commit hooks, else None."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a in ("-c", "--config-env"):
            form = _config_flag_form(a, args[i + 1] if i + 1 < len(args) else "$")  # a substitution left no setting
            i += 2
        elif a.startswith("--config-env="):
            form = _config_flag_form("--config-env", a.split("=", 1)[1])
            i += 1
        else:
            form = None
            i += 2 if a in _GIT_VALUE_OPTIONS else 1
        if form is not None:
            return form
    if i >= len(args):
        return None
    from scout.kb.raw_read import fold

    subcommand, rest = fold(args[i]), args[i + 1 :]  # git refuses `git COMMIT`: folding only over-denies
    if _dynamic(subcommand):
        return "git <unknown>"
    if subcommand in _WRITES_COMMITS:
        return subcommand
    if subcommand == "update-ref":
        return subcommand if _moves_a_branch(rest) else None
    if subcommand == "hash-object":
        return "hash-object -t commit" if _writes_a_commit_object(rest) else None
    if subcommand == "config":
        return _git_config_form(rest)
    return _no_verify_form(subcommand, rest) if subcommand in _RUNS_HOOKS else None


# How _PROTECT is asked about a path: False, a write of that path; True, its removal (or a move away from it);
# TREE, a folder written anywhere below (an extract's, ditto's target); PREFIX, a name the program writes files
# that start with (split's ``x`` makes ``xaa``, ``xab``…). TREE and PREFIX are truthy: a caller that knows only
# writes and removals takes them as the stricter one.
TREE = "tree"
PREFIX = "prefix"


@dataclass(frozen=True)
class FindSpec:
    """One starting point of a ``find`` (or ``fd``) and the tests that narrow what it matches, for the gate to
    walk as find would (scout.kb.hook_paths.find_matches). A test the gate doesn't read leaves every path below
    the starting point a match."""

    root: str  # the starting point, as written
    cwd: str  # the folder find runs in, as run_escape keeps one
    names: tuple[str, ...] = ()  # -name patterns a match's name fits, all of them
    inames: tuple[str, ...] = ()  # -iname, letter case ignored
    paths: tuple[str, ...] = ()  # -path/-wholename patterns, against the path as find prints it
    ipaths: tuple[str, ...] = ()
    maxdepth: int | None = None
    mindepth: int = 0
    follow: bool = False  # -L: it descends into linked folders
    unread: bool = False  # a test the gate doesn't read narrows what it matches (not: no test at all)
    # Nothing narrows it and it only deletes (`find R -delete`): it takes the start point and all below it, as
    # `rm -rf R` does, and is judged as that (review of #855, round 3).
    whole: bool = False


# In a template: the path of each match, the folder holding it, and its name (an -execdir command's `{}` is
# `./NAME`, in that folder).
MATCH, MATCH_FOLDER, MATCH_NAME = "\ue013", "\ue014", "\ue016"


@dataclass(frozen=True)
class FoundWrite:
    """A write (or removal) of a path made from each path a find matches: ``template``, with :data:`MATCH` for
    the match, :data:`MATCH_FOLDER` for the folder holding it and :data:`MATCH_NAME` for its name (``-exec cp x
    {}``, ``{}.bak``, an ``-execdir`` command's ``hooks/pre-commit`` or ``./{}``). ``removes``: the path is removed
    (``-delete``, ``rm {}``), judged as a removal is, not as a folder written below. Truthy, so a caller that knows
    only writes and removals takes it as one."""

    spec: FindSpec
    template: str
    removes: bool = False


WriteKind = bool | str | FoundWrite
# Set by run_escape for the call in progress: decides a written, removed or linked path against
# scout.kb.hook_paths (resolving symlinks, so `ln -s` then `echo >` is caught). None: spelling only.
_PROTECT: Callable[[str, WriteKind], str | None] | None = None
# And whether reading a path reads one of Scout's secrets (best effort: only the paths a command spells out).
_SECRET: Callable[[str, bool], str | None] | None = None  # (path, covers: every file below it is read)
# And whether a reading command's file (scout.kb.raw_read's readers) is a KB note, by the path the shell hands it.
_KB_READ: Callable[[str, str], str | None] | None = None
# And what a git call reads (scout.kb.git_read): its tree paths and pathspecs, from the folder it runs in.
_GIT_READ: Callable[[GitRead, str], str | None] | None = None
# And whether the folder a `cd` names is there: True, False, or None for a path the gate can't work out.
_FOLDER: Callable[[str], bool | None] | None = None
# And where the commands git runs for the call go (`git rebase -x 'cmd'`), for the gate to judge as its own.
_EMBEDDED: list[str] | None = None
# The forms that callback returns: a read of a KB note, and a read whose path the gate can't work out.
KB_READ = "a knowledge-base read"
UNRESOLVED_READ = "a read the gate can't resolve"
# And the files a script word may name (scout.kb.script_files): `sh x.sh`, `./x.sh`, `source x.sh`. Given the word
# (as the shell hands it over, from the folder it runs in) and how it is run ("run", "source", "word", or "locate"
# for a path the command writes, which is only resolved), every file it may be; None when the gate can't work the
# path out. The form a script the gate can't read is refused as:
_SCRIPT: Callable[[str, str], list[Script] | None] | None = None
SCRIPT_FORM = "a script the gate can't read"
# How much script text one command may have judged (each shift of a script's arguments counts again): about the
# hook's payload cap, so a script can't make the gate slow enough that the hook times out, which allows the call
# (review of #840: a 64 KiB script took 17 s). Past it, a script is refused (TOO_MUCH_SCRIPT), the vault's own too.
MAX_SCRIPT_BYTES = 32 * 1024
TOO_MUCH_SCRIPT = f"{SCRIPT_FORM} (more script text than the gate checks in one command)"
# How long one command's walk may take before it stops and refuses the command (TOO_SLOW): the hook's timeout is
# 15 s, and a hook that times out allows the call. Neither form is ever recorded (_recordable).
DEADLINE_S = 8.0
# How many calls of its own functions one script's text may have judged, and how many walks of script text one
# command may (each shift of a script's arguments is a walk). The command's own text keeps MAX_CALLS: it is at most
# the hook's payload. A script's helper is called on every line (the replay of #840: over 32 calls in the vault's
# research and dreaming tooling), so its cap is set by cost: MAX_SCRIPT_BYTES and DEADLINE_S bound the time. Past
# either, the script is refused in its own words (TOO_MANY_IN_SCRIPT) and never recorded: what follows the cap
# would go unjudged.
MAX_SCRIPT_CALLS = 512
# A call costs its body's size, so the bodies judged for one script's calls are capped too: about 40 KiB of body
# text is a second of walking (measured after #856's per-segment link checks), so this is some 1.5 s at worst, under
# the deadline with the text itself even on a machine loaded some fivefold.
MAX_SCRIPT_CALL_BYTES = 64 * 1024
MAX_SCRIPTS = 128
TOO_MANY_IN_SCRIPT = f"{SCRIPT_FORM} (too many function calls or nested scripts to check)"
TOO_SLOW = f"{SCRIPT_FORM} (too much to check in time)"
_REMOVERS = {"rm", "rmdir", "unlink", "shred", "mv"}
# Per call: how many paths were checked (above the cap the command is denied as too complex to check, so a run
# can't make the gate slow enough to time out: review of #637), the shell variables set so far
# (`d=.claude; echo > $d/x`, each with every value it can take: a `for` loop's words), and the here-documents.
MAX_CHECKED_PATHS = 256
# Paths a read spells out in full (no glob, variable or `~`): a stat each, so a longer list may be checked.
MAX_LITERAL_READS = 4096
# How deep `sh -c`, `eval` and substitutions nest before a run's command counts as too complex to check.
MAX_DEPTH = 6
_STATE: dict[str, Any] = {
    "checked": 0, "secrets": 0, "reads": 0, "literal": 0, "vars": {}, "bodies": [], "unparsed": False, "capped": False,
    "parsing": False, "fs_changed": "", "links": [], "expanded": set(), "lists": [], "git_env": False, "made": [],
    "gone": [], "makes": None, "mktemp_nonce": "", "mktemps": set(), "mktemp_calls": 0, "command": "",
    "glob_options": None, "home": None, "engine_clones": [], "texts": [],
    "run_path": "", "made_links": [], "opaque_trees": [], "link_refusal": None, "place": None, "session_cwd": None,
    "made_folds": [], "made_set": set(), "made_ops": set(), "link_steps": 0, "link_spellings": [],
    "opaque_spellings": [], "opaque_first": [], "scanned": {}, "scan_left": 0, "fold_cache": {}, "reorders": False,
    "cdpath": False, "exported": set(),
    "words": {}, "functions": {}, "calls": 0, "literals": 0,
    "defining": False, "aliased": set(), "sourced": False, "locals": [], "escaped": [], "body_depths": [],
    "hashed": {}, "found": [],
    "procsubs": [], "fed_group": None,
    "seq": 0, "writes": [], "blind": [], "script_runs": [], "script_cache": {}, "scripts": 0, "repeats": False,
    "recording": [], "handed_kb": [], "cmdv": {}, "cmdv_ok": False, "cmdv_vars": set(),
}  # fmt: skip
_VAR = re.compile(r"\$\{(\w+)\}|\$(\w+)")
# An interpreter given its program inline or on stdin.
_INTERPRETER = re.compile(r"^(python[0-9.]*|pypy[0-9.]*|perl[0-9.]*|node|nodejs|ruby|php|deno|bun)$")
_MODULE_FLAGS = {"-m"}  # python -m module: a program from a file, not inline
# Each quote style scanned on its own, so a single-quoted path inside a double-quoted program is still seen.
_PATH_LITERALS = (
    re.compile(r"'([^'\n]{1,512})'"),
    re.compile(r'"([^"\n]{1,512})"'),
    re.compile(r"""(?<![\w.$-])((?:~|\.{1,2}|[\w.@-]+)?/[^\s'"();|&<>,]+)"""),
)
# What an inline program does that writes, removes or links files, or starts another program (which can do any
# of that). A program with none of these is only read: its paths aren't checked (review round 3, must-fix 2).
_PROGRAM_WRITES = re.compile(
    r"""\.write_(?:text|bytes)\s*\(
    |\bos\.(?:replace|renames?|remove|unlink|symlink|link|rmdir|removedirs|truncate|mkfifo|mknod|chmod|chown|lchown
        |utime|system|popen|exec\w*|spawn\w*|posix_spawnp?)\s*\(
    |\bos\.open\s*\([^)]*O_(?:WRONLY|RDWR|CREAT|TRUNC|APPEND)
    |\bshutil\.(?:copy\w*|move|rmtree|chown|make_archive|unpack_archive)\s*\(
    |\.(?:unlink|rename|symlink_to|hardlink_to|link_to|touch|chmod|rmdir)\s*\(
    |\bsubprocess\b|\bPopen\s*\(|\bpty\.spawn\b
    |\b(?:writeFile|appendFile|copyFile|createWriteStream|rename|unlink|rm|rmdir|symlink|link|truncate|cp|chmod|exec
        |spawn|execFile|write|open|mkdtemp)Sync\b|\b(?:writeFile|appendFile|copyFile|createWriteStream)\b|\bchild_process\b
    |\bFile\.(?:write|delete|unlink|rename|symlink|link|chmod|truncate|new)\b|\bIO\.(?:write|popen)\b
    |\bFileUtils\b|\bDir\.(?:mkdir|rmdir|delete|unlink)\b|%x[({\[]
    |\bDeno\.(?:write\w*|remove|rename|symlink|link|truncate\w*|chmod\w*|copyFile\w*|create\w*|open\w*|run|Command)\b
    |\b(?:system|exec|qx|shell_exec|passthru|proc_open|popen|file_put_contents|fopen|unlink|rename|symlink|link
        |copy|tempnam|chmod|truncate)\s*[({]
    |\b(?:unlink|rename|symlink|link|truncate|chmod)\s+[$"'@]
    """,
    re.VERBOSE,
)
# open() with a mode that writes (Python, Ruby: 'w', 'a', 'x', '+'; Perl: '>', '>>', '+<', '|').
_OPEN_CALL = re.compile(r"\bopen\s*\(?")
_WRITE_MODE = re.compile(
    r"""(['"])\s*(?:[rbtU]*[wax+][rbt+]*|>>?|\+[<>]|\|-?|-\|)\s*\1|(['"])\s*>>?[^'"\n]+\2|\bmode\s*="""
)
# Calls whose arguments are what a program writes: a runner script named here is written, not run (must-fix 2d).
_WRITE_TARGET_CALL = re.compile(
    r"""\b(?:open|fopen|writeFileSync|writeFile|appendFileSync|appendFile|createWriteStream|file_put_contents
        |copyFileSync|copyFile|renameSync|unlinkSync|symlinkSync|rmSync|cpSync|write_text|write_bytes|symlink_to
        |hardlink_to|touch|unlink|rename|symlink|link|truncate|chmod)\s*\(
    |\b(?:File|IO)\.(?:write|open|delete|unlink|rename|symlink|link)\s*\(
    |\bos\.(?:replace|renames?|remove|unlink|symlink|link|truncate|chmod)\s*\(
    |\bshutil\.(?:copy\w*|move|rmtree)\s*\(
    |\bPath\s*\(""",
    re.VERBOSE,
)
# Runs call these all the time, from the shell and from their programs: naming one isn't writing it.
_INVOKED = {"scoutctl", "git-safe-commit.sh"}
# 'a' + 'b', 'a' 'b' -> 'ab': a protected name split across literals is still that name.
_ADJACENT_LITERALS = re.compile(r"""(['"])\s*\+?\s*(['"])""")
# And the owner's Hugging Face login (scout.kb.hook_paths.hf_token_files), as an inline program would spell it.
_SECRET_WORDS = re.compile(
    r"\.scout-secrets|SCOUT_SECRETS_DIR|huggingface[/\\]+(?:token|stored_tokens)\b|HF_TOKEN_PATH", re.IGNORECASE
)
_TELEGRAM_AFTER = re.compile(r"""^[\s'"/,)+]*(?:telegram-bot-token|telegram-chat-id)\b""")
# Commands that only list or test a path, never read what is in it.
_LISTS_ONLY = {"ls", "stat", "test", "[", "[["}
# Parameters that only ever hold digits: a path built from one can't name a protected file.
_DIGIT_PARAMS = re.compile(r"\$\$|\$\{?(?:RANDOM|PPID|SECONDS|EPOCHSECONDS|BASHPID)\b\}?")


def _substitute(path: str) -> list[str]:
    """``path`` with the variables this command set put in, once for each value they can take (a ``for`` loop's
    words); unknown ones stay as written, and so does a command substitution's placeholder."""
    known: dict[str, list[str]] = _STATE["vars"]
    found = [m[1] or m[2] for m in _VAR.finditer(path)] + [m[1] for m in _PARAM.finditer(path)]
    names = [n for n in dict.fromkeys(found) if n in known and known[n]]
    out = [path]
    for name in names:
        out = [_put(one, name, value) for one in out for value in known[name]]
        if sum(len(one) for one in out) > MAX_VAR_VALUE * 4:
            return [path]  # longer than the gate follows: left as written, a word built at run time
        if len(out) > MAX_CHECKED_PATHS:  # more values than are checked: the call is refused, never cut short
            _STATE["capped"] = True
            return out[:MAX_CHECKED_PATHS]
    return out


def _put(text: str, name: str, value: str) -> str:
    """``text`` with ``$name`` / ``${name}`` replaced by ``value``, and ``${name:-word}``, ``${name%pattern}`` and the
    rest of :data:`_PARAM` worked out from it."""

    def op(m: re.Match[str]) -> str:
        if m[1] != name:
            return m[0]
        found = param_value(value, m[2] or m[4], m[3] if m[2] else m[5])
        return m[0] if found is None else found

    def one(m: re.Match[str]) -> str:
        return value if (m[1] or m[2]) == name else m[0]

    return _VAR.sub(one, _PARAM.sub(op, text))


# `${NAME:-word}` and kin (m[2], m[3]); `${NAME%pattern}`, `%%`, `#`, `##` (m[4], m[5]). A nested `${` is left alone.
_PARAM = re.compile(r"\$\{([A-Za-z_]\w*)(?:(:?[-=+?])([^{}]*)|(%%?|##?)([^{}]*))\}")


def param_value(value: str | None, op: str, word: str) -> str | None:
    """What ``${NAME<op>word}`` expands to when NAME holds ``value`` (None: unset); None when the gate can't know
    (``${X:?}``, or a value it only has a placeholder for)."""
    if op in (":-", ":="):
        return word if not value else value
    if op in ("-", "="):
        return word if value is None else value
    if op == ":+":
        return word if value else ""
    if op == "+":
        return word if value is not None else ""
    if op in (":?", "?"):
        return value or None
    if value is None:
        return ""
    if "$__scout_" in value:
        return None
    import fnmatch

    word = python_glob(word)  # the shell's `[^…]` negation, as fnmatch spells it
    cuts = range(len(value) + 1)
    if op == "%":  # the shortest suffix that matches
        return next((value[:i] for i in reversed(cuts) if fnmatch.fnmatchcase(value[i:], word)), value)
    if op == "%%":
        return next((value[:i] for i in cuts if fnmatch.fnmatchcase(value[i:], word)), value)
    if op == "#":
        return next((value[i:] for i in cuts if fnmatch.fnmatchcase(value[:i], word)), value)
    return next((value[i:] for i in reversed(cuts) if fnmatch.fnmatchcase(value[:i], word)), value)  # ##


# How long a variable's value may grow before the gate stops following it: `a1=$a0$a0` thirty times doubles it past
# what can be checked before the hook's timeout (review of #840, round 10). Past it, the value is one the gate
# doesn't know (a substitution's), so a word built from it is judged as built at run time.
MAX_VAR_VALUE = 16 * 1024


def _set_var(name: str, values: list[str]) -> None:
    if name != _SUBST_NAME:
        if sum(len(v) for v in values) > MAX_VAR_VALUE:
            values = [SUBST]
        _STATE["vars"][name] = values
    deadline = _STATE.get("deadline")
    if deadline is not None and time.monotonic() > deadline:
        _STATE["late"] = True  # past the deadline inside a segment: refused at the next check (_segment_escape)


def _record_vars(words: list[str]) -> None:
    """Remember what this segment sets: ``VAR=…`` alone, ``export``/``local``/… ``VAR=…``, a ``for`` loop's words;
    ``read``, ``mapfile`` and ``printf -v`` set a value nobody can know."""
    while words and words[0] in _KEYWORDS:
        words = words[1:]
    if not words:
        return
    if all(_ASSIGN.match(w) for w in words):
        assignments = words
    elif words[0] in ("export", "declare", "typeset", "local", "readonly"):
        assignments = [w for w in words[1:] if _ASSIGN.match(w)]
        if words[0] == "export" or any(re.fullmatch(r"-[A-Za-z]*x[A-Za-z]*", w) for w in words[1:]):
            _STATE["exported"].update(w.split("=", 1)[0] for w in words[1:] if re.fullmatch(r"[A-Za-z_]\w*(=.*)?", w))
    elif words[0] == "for" and len(words) >= 2:
        values = [v for w in words[3:] for v in _substitute(w)] if words[2:3] == ["in"] else [SUBST]
        _set_var(words[1], values or [SUBST])
        return
    elif words[0] in ("read", "mapfile", "readarray") or (words[0] == "printf" and "-v" in words[1:-1]):
        names = words[words.index("-v") + 1 : words.index("-v") + 2] if words[0] == "printf" else words[1:]
        for name in names:
            if re.fullmatch(r"[A-Za-z_]\w*", name):
                _set_var(name, [SUBST])
        return
    else:
        return
    for word in assignments:
        name, _, value = word.partition("=")
        _set_var(name, _substitute(value))


def _program_flags(interpreter: str, args: list[str]) -> tuple[list[str], bool]:
    """An interpreter's inline programs (``-c``/``-e`` values) and whether it reads its program from stdin."""
    python = interpreter.startswith(("python", "pypy"))
    letters = "c" if python else "r" if interpreter == "php" else "eE"
    if interpreter == "deno" and args[:1] == ["eval"]:
        return args[1:2], False
    programs: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        node_print = interpreter in ("node", "nodejs", "bun") and a == "-p"
        if a in ("--eval", "--print") or node_print or re.fullmatch(rf"-[A-Za-z]*[{letters}]", a):
            if i + 1 < len(args):
                programs.append(args[i + 1])
            i += 2
            if python:
                break  # python -c: the rest is the program's argv
            continue
        if re.fullmatch(rf"-[{letters}].+", a):
            programs.append(a[2:])
            if python:
                break
            i += 1
            continue
        if a == "-":
            return programs, True
        if a in _MODULE_FLAGS or not a.startswith("-"):
            return programs, False  # a module or a script file: its program isn't in the command
        i += 1
    return programs, not programs


def _stdin_for_reads(segment: str, herestrings: list[str], fed: str | None, command: str) -> list[str]:
    """:func:`_stdin_programs` for the KB judge: a program piped in by anything but ``echo``/``printf`` (``tee``,
    ``{ …; }``, a file) is one the gate can't read, marked :data:`scout.kb.program_reads.PIPED` with the whole
    command's text (a KB name anywhere in it denies)."""
    from scout.kb.program_reads import PIPED

    bodies = _segment_bodies(segment)
    if bodies or herestrings or fed is None:
        return [*bodies, *herestrings]
    if re.match(r"\s*(?:echo|printf)\s", fed) and not re.search(r"[|;&`]|\$\(", fed):
        return [fed]
    return [PIPED + command]


def _stdin_programs(segment: str, herestrings: list[str], fed: str | None) -> list[str]:
    """What a program reading its program from stdin gets: this segment's here-documents and here-strings, else
    the segment piped into it (``fed``: its text, and its own here-documents)."""
    bodies = _segment_bodies(segment)
    if bodies or herestrings:
        return [*bodies, *herestrings]
    if fed is not None:
        return [fed, *_segment_bodies(fed)]
    return []


def _segment_bodies(segment: str) -> list[str]:
    bodies: list[tuple[str, bool]] = _STATE["bodies"]
    return [bodies[int(m[1])][0] for m in _HD_MARK.finditer(segment) if int(m[1]) < len(bodies)]


def _program_writes(program: str) -> bool:
    if _PROGRAM_WRITES.search(program):
        return True
    return _OPEN_CALL.search(program) is not None and _WRITE_MODE.search(program) is not None


def _write_targets(program: str) -> set[str]:
    """The string literals inside a writing call's arguments (``open('x', 'w')``, ``Path('x').write_text``)."""
    out: set[str] = set()
    for m in _WRITE_TARGET_CALL.finditer(program):
        end = min(_close(program, m.end(), ")"), m.end() + 2000)
        for pattern in _PATH_LITERALS[:2]:
            out.update(lit[1] for lit in pattern.finditer(program[m.end() : end]))
    return out


def _inline_paths(raw: str) -> list[str]:
    """The string literals in a program's text that could be a path: quoted, no whitespace, with a ``/`` or a
    leading ``~`` (a Perl mode prefix, ``">.git/x"``, dropped). Prose that mentions a path isn't one."""
    out: list[str] = []
    for pattern in _PATH_LITERALS[:2]:
        for m in pattern.finditer(raw):
            text = re.sub(r"^(?:\+?[<>]{1,2}|\|)\s*", "", m[1].strip())
            if text and not any(ch.isspace() for ch in text) and ("/" in text or text.startswith("~")):
                if text not in out:
                    out.append(text)
    return out[:MAX_CHECKED_PATHS]


# A program that hands a string to a shell: each of its string literals may be a shell command.
_RUNS_SHELL = re.compile(
    r"shell\s*=\s*True|\bos\.(?:system|popen)\b|\bgetoutput\b|\bgetstatusoutput\b|\b(?:execSync|exec|system"
    r"|shell_exec|passthru|popen|qx)\s*[({]|%x[({\[]"
)


def _program_escape(program: str, cwd: str, depth: int = 0) -> str | None:
    """Whether an inline program writes what decides which checks run, or reads a secret (a run's call only)."""
    from scout.kb import hook_paths

    joined = _ADJACENT_LITERALS.sub("", program)
    if _SECRET is not None:
        for m in _SECRET_WORDS.finditer(joined):
            if not _TELEGRAM_AFTER.match(joined[m.end() : m.end() + 64]):
                return hook_paths.SECRETS
    if not _program_writes(joined):
        return None
    if _RUNS_SHELL.search(joined):
        for pattern in _PATH_LITERALS[:2]:
            for lit in pattern.finditer(joined):
                # A string the program may hand a shell: its command words are a guess, so they are judged as
                # written (a literal is as likely prose as a command).
                _STATE["literals"] += 1
                try:
                    found = _run_escape(lit[1], depth + 1) if any(ch.isspace() for ch in lit[1]) else None
                finally:
                    _STATE["literals"] -= 1
                if found is not None and found != "detach":
                    return found
    targets = _write_targets(joined)
    for path in _inline_paths(joined):
        if _dynamic(path):
            continue  # "$" in a program's string isn't a shell variable (must-fix 2c)
        if _basename(path.rstrip("/")) in _INVOKED and path not in targets:
            continue  # scripts/scoutctl run, not written (must-fix 2d)
        found = _check(path, False, cwd)
        if found is not None:
            return found
    # A program that writes and names a protected file however it builds the path: os.path.join, Path / "…",
    # os.sep, concatenation (should-fix 3). chr() and base64 still get past this; the OS sandbox (1c) doesn't.
    # Only a literal that could be a path counts (no whitespace): a note's prose may name a runner script.
    for pattern in _PATH_LITERALS[:2]:
        for lit in pattern.finditer(joined):
            if not any(ch.isspace() for ch in lit[1]) and hook_paths.protected_token(lit[1]):
                return hook_paths.INLINE_WRITE
    return None


def _check(path: str, removes: WriteKind, cwd: str) -> str | None:
    """Ask _PROTECT about one path (each value its variables can take), counting it against the per-call cap."""
    from scout.kb import raw_read
    from scout.kb.hook_paths import TOO_MANY

    assert _PROTECT is not None
    # Each word a brace list makes, beside the word as written (`rm -rf R/{.git,src}`: review of #855, round 3).
    values = list(dict.fromkeys(_substitute(_tilde_dirs(path))))
    for value in list(values):
        expanded = raw_read.brace_expand(value)
        if expanded is None:
            return TOO_MANY
        values += [one for one in expanded if one not in values]
    for one in values:
        _STATE["checked"] += 1
        if _STATE["checked"] > MAX_CHECKED_PATHS:
            return TOO_MANY
        found = _PROTECT(one if one.startswith(("/", "~", "$")) else cwd + one, removes)
        if found is not None:
            return found
    return None


def _secret_read(words: list[str], reads: list[str], cwd: str) -> str | None:
    """Whether a command names one of Scout's secrets (best effort: a path it spells out, or one after a ``cd``)."""
    from scout.kb import raw_read
    from scout.kb.hook_paths import TOO_MANY

    if _SECRET is None or (words and _program(words[0]) in _LISTS_ONLY):
        return None
    for word in [*words[1:], *reads]:
        word = word.split("=", 1)[1] if word.startswith("--") and "=" in word else word.lstrip("@<")  # @file
        if not (cwd or "/" in word or word.startswith(("~", "$"))) or word.startswith("-"):
            continue
        # The shell expands braces first, a zsh group too (`_zsh_groups` wrote it as one): `~/.scout-{secrets,x}`.
        expanded = raw_read.brace_expand(word)
        if expanded is None:
            return TOO_MANY
        for one in (one for alt in expanded for one in _substitute(_tilde_dirs(alt))):
            _STATE["secrets"] += 1
            if _STATE["secrets"] > MAX_CHECKED_PATHS:
                return None
            found = _SECRET(one if one.startswith(("/", "~", "$")) else cwd + one, False)
            if found is not None:
                return found
    return None


def _kb_read(
    words: list[str],
    reads: list[str],
    cwd: str,
    fed: str | None,
    oldpwd: str | None = None,
    stdin: list[str] | None = None,
    segment: str = "",
    writes: list[str] | None = None,
    *,
    handed_stdin: bool = False,
    programs: list[str] | None = None,
) -> str | None:
    """Ask _KB_READ about each file a reading command reads (scout.kb.raw_read's readers, past their prefixes),
    and each input redirect, as the shell hands them over: brace lists expanded, the command's own variables put
    in, from the folder it runs in (``cd``, ``env -C``). An ``xargs`` reader also reads what it is fed: the words
    ``echo``/``printf`` print, files under the folders a lister names (``git ls-files``, ``find``, ``grep -l``,
    ``rg -l|--files``), and from any other command files the gate can't see. Counted against the per-call caps."""
    from scout.kb import raw_read

    assert _KB_READ is not None
    lead = next((w for w in words if w not in raw_read._KEYWORDS), None)
    # (word, folder it runs in, how it reads: "file", "folder" or "covers", see KB_READ_HOW)
    targets = [] if lead == "[[" else [(word, cwd, "file") for word in reads]  # `[[ a < b ]]` compares
    roots: list[tuple[str, str, str]] = []
    linked: set[tuple[str, str]] = set()
    stripped = raw_read._strip(words)
    name = raw_read._command_name(stripped.words[0]) if stripped.words else ""
    # A bare `grep`/`find` may be the shell snapshot's ugrep/bfs (raw_read.run_models): its operands count either way.
    models = raw_read.run_models(stripped.words[0], name, stripped.words[1:]) if name in raw_read._READ_COMMANDS else []
    for model, args in models:
        operands = raw_read.read_operands(model, args)
        if operands is not None:
            where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
            how = "folder" if raw_read.reads_folders(model, args) else "file"
            # Following links (`grep -R`, `rg -L`, `find -L`) or handing on what it finds (`find … -exec cp -RL {}`), a
            # read of a folder above one this command made unknown reaches into it (_below_planted's `whole`).
            whole = raw_read.follows_links(model, args) or _runs_on_found(model, args)
            if how == "folder" and raw_read.reads_contents_below(model, args):
                how = "recursive"  # the KB's "folder", and every file below it for Scout's secrets
                # `rg x`, `grep -r x`: the folder it runs in, unless it searches a stdin it is handed
                # (`ps | rg x`, `rg x < f`; ``stdin`` or an input redirect: review of #865, N1)
                handed = handed_stdin or fed is not None or bool(reads)
                if not operands and not stripped.fed and not (handed and raw_read.searches_stdin(model, args)):
                    targets.append((".", where, "cwd"))
            if stripped.fed:
                names, listed = _fed_sources(fed)
                roots = [(root, cwd, "covers") for root in listed]
                marker = _replace_string([_unshield(w) for w in words])
                if marker is not None and not any(marker in o for o in operands):
                    marker = "".join(_SHIELD.get(c, c) for c in marker)  # `xargs -I{} cat "{}"`
                if marker is None:
                    operands = [*operands, *names]
                else:  # `xargs -I{} cat {}`: each input line goes where the marker is
                    given = names or [UNSEEN_INPUT]
                    operands = [o.replace(marker, n) for o in operands for n in (given if marker in o else [""])]
                    if listed and any(marker in o and o != marker for o in stripped.words[1:]):
                        operands.append(UNSEEN_INPUT)  # a listed path inside a longer word: not one the gate can judge
            if not operands and where and _reads_its_folder(name, stripped.words[1:]):
                # No operand: it reads the folder it runs in (`ls`, `grep -r x`), here one a `cd` (a sourced
                # script's too) moved the shell to (review of #840, round 10).
                operands, how = ["."], "folder"
            targets += [(word, where, how) for word in operands]
            if whole:
                linked.update((word, where) for word in operands or ["."])  # a recursive search's own `.`
    if stripped.words:
        targets += _other_targets(
            name,
            stripped,
            cwd,
            fed,
            oldpwd,
            stdin or [],
            words,
            segment,
            writes or [],
            redirected=bool(reads),
            programs=programs,
        )
        if (name in raw_read._ARCHIVERS or name in raw_read._COMPRESSORS) and not raw_read._other_models(name):
            # What it archives or compresses, placed as a lister's root (`tar -cf - .`, `zip -r x.zip ~/link`).
            where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
            inputs, _lists = raw_read._archive_inputs(name, stripped.words[1:])
            targets += [(word, where, "covers") for word in inputs if word != raw_read._UNSEEN]
    for word, where, how in [*targets, *roots]:
        if how == "deny":
            return KB_READ  # a program naming the KB where the scan can't judge it (_other_targets)
        if how == BUILT_COMMAND:
            return BUILT_COMMAND
        if how == "kb_edit":
            found = _KB_READ(word, "kb_edit")
        else:
            found = _judge_read(word, where, how, oldpwd, whole=(word, where) in linked)
        if found is not None:
            return found
    for word, where in linked - {(word, where) for word, where, _how in targets}:
        if _below_planted(where + word, whole=True):  # `grep -R x` searches `.`, which it doesn't name
            return KB_READ
    return None


def _plant_later(roots: list[str]) -> None:
    """Make ``roots`` unknown from the next segment on (:func:`_planted_done`): this one's own operands (`tar -xf
    out/a.tar -C out`, the archive it reads) were there before it ran, and it is judged once per spelling of its
    command words."""
    _STATE["planted_next"].setdefault(_STATE.get("depth_now", 0), []).extend(roots)


def _planted_done(depth: int) -> None:
    """The segment at ``depth`` is judged: what it made unknown is so for the rest of the command."""
    _STATE["planted"].extend(_STATE["planted_next"].pop(depth, []))
    _STATE["planted_moved"].pop(depth, None)


def _other_targets(
    name: str,
    stripped: _Stripped,
    cwd: str,
    fed: str | None,
    oldpwd: str | None,
    stdin: list[str],
    words: list[str] | None = None,
    segment: str = "",
    writes: list[str] | None = None,
    *,
    redirected: bool = False,
    programs: list[str] | None = None,
) -> list[tuple[str, str, str]]:
    """What :mod:`scout.kb.other_reads` says the command reads beyond its operands, as ``_kb_read`` targets: a
    copy's sources (none when it copies into the KB), the files a stdin list names, the paths a program opens
    as written (no glob or ``~``, and no ``$`` but one the shell fills in before the program sees it:
    ``sed "r $(…)"``), the environment variables a program opens (awk's ``ENVIRON["F"]``, from a ``F=…`` the
    command sets or the run's own), and :data:`PROGRAM_PATH` for a path it builds at run time.
    ``stdin``: the programs an interpreter reading its program from stdin gets (``python3 - <<EOF``)."""
    from scout.kb import raw_read
    from scout.kb.other_reads import SENDERS, into_kb_counts, other_reads
    from scout.kb.program_reads import INTERPRETER

    args = stripped.words[1:]
    if name in SENDERS:
        return _sender_targets(name, stripped, cwd, fed, words or stripped.words)
    # `sh /tmp/x.sh N`: a script file the shell runs (the shell is taken as a prefix, so it's `x.sh N` here)
    if stripped.words and _after_shell(words or [], len(stripped.words)):
        at = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
        return _shell_script_run(stripped.words[0], args, at, oldpwd)
    if not INTERPRETER.fullmatch(raw_read.program_name(name)):  # a program's text keeps its braces
        args = _fed_operands(_brace_words(args), stripped, fed, words or [])
    interpreter = INTERPRETER.fullmatch(raw_read.program_name(name)) is not None
    # What it reads on stdin: an interpreter's program (piped text it can't read marked PIPED), or the texts jq's
    # `-f /dev/stdin` gets.
    texts = (programs or []) if raw_read.program_name(name) == "jq" else stdin
    other = other_reads(name, args, texts)  # the words as quoted: a quoted `*` in a copy's source is no glob
    # A program's text as the shell passes it. For an interpreter it is the program: the quoted parse blanks its
    # `[*?{}` (`f"{open(x).read()}"`, `s.split("/")[-1]`), so it may find nothing, or a program that doesn't parse.
    unquoted = other_reads(name, [_unshield(w) for w in args], texts) if interpreter or other else None
    if interpreter:  # the program as it runs decides: one it finds nothing in reads nothing
        if unquoted is None:
            return []
        other = other or unquoted
        program = unquoted
        if other is not unquoted:
            # Which operands it reads, the program as it runs says too: a loop over `sys.argv[1:]` or a Ruby block
            # is nothing the quoted parse can read (its `[` and `{` are blanked). Each word as the command quoted it.
            spellings: dict[str, list[str]] = {}
            for word in args:
                spellings.setdefault(_unshield(word), []).append(word)
            more = [(w, how) for word, how in program.reads for w in spellings.get(word, [word])]
            other.reads = list(dict.fromkeys([*other.reads, *more]))
    elif other is None:
        return []
    else:
        program = unquoted or other
    where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
    if (other.trees or other.archives) and _plants(other, where, oldpwd):
        return [("", where, "deny")]  # it plants a link into the KB where a later read can't be seen
    _moves_planted(other, name, where, oldpwd)
    if (interpreter or raw_read.program_name(name) == "perl") and _operand_planted(args, where):
        return [("", where, "deny")]  # what its program does with a planted folder can't be told
    run_script = False
    if other.script is not None:
        script = other.script
        bare = _bare_run(other, stripped, words or [], segment, stdin, fed, redirected=redirected, where=where)
        after = bare and any(name == VAULT_SCRIPT_RUN for name, _targets, _sets in _STATE.get("prior", []))
        how = SCRIPT_AFTER if after else SCRIPT if bare else SCRIPT_PLAIN
        verdict = _judge_read(other.script, where, how, oldpwd)
        run_script = verdict == RUN_SCRIPT_RUN
        if run_script:
            verdict = None
            inline = _run_script_inline(name, args, other.script, stdin, segment, words or [], where, oldpwd)
            if inline is not None:  # its text, judged as the program it is (its operands read as it reads them)
                other = program = inline
                run_script = False
        if verdict == VAULT_SCRIPT_RUN:  # one of the vault's own scripts: recorded, and its operands judged below
            _STATE["vault_now"] = True
            verdict = None
        if verdict == TRUSTED_SCRIPT:  # Scout's own script, as scoutctl (the gate records the run of it)
            if _copies_out(other, where, oldpwd, writes or []):
                return [("", where, "deny")]
            _STATE["trusted_now"] = True
            return []
        if verdict is not None:
            return [(script, where, how)]  # denied (DENY_UNRESOLVED_READS): _kb_read hands that on
    out: list[tuple[str, str, str]] = []
    if any(n.startswith("PYTHON") for n, _v in stripped.assignments):  # PYTHONSTARTUP, PYTHONPATH…: code not here
        out.append((PROGRAM_PATH, where, "file"))
    built_run = program.runs_built  # the program as the shell passes it decides (the quoted parse blanks `{[`)
    if built_run and _names_what_runs_guard(_STATE.get("command", segment)):
        out.append(("", where, BUILT_COMMAND))  # `subprocess.run([sys.argv[1], "push"])` with `git` in the command
    from scout.kb.raw_read import compressor_stdout_dests

    dests = [*other.dests, *compressor_stdout_dests(name, args, writes or [])]  # `gzip -c a > knowledge-base/a.gz`
    into_kb = any(_judge_read(dest, where, "dest", oldpwd) == KB_READ for dest in dests)
    if not (into_kb and into_kb_counts(other)):
        # `ln -s T DIR` points DIR/T's name at DIR/T: that's only so when DIR is a folder (else the link is DIR)
        skip = {w for w, dest in other.in_dest if _judge_read(dest, where, IS_DIR, oldpwd) != IS_DIR}
        mover = raw_read.program_name(name) in _MOVERS
        out += [
            # a run's own script's operands (outside the vault and the plugin): recorded, not judged
            (word, where, SCRIPT_OPERAND if run_script and word != other.script else _moved(how, mover))
            for word, how in other.reads
            if word not in skip
        ]
        if other.stdin_list:
            names, listed = _fed_sources(fed)
            out += [(n, where, "file") for n in names] + [(root, cwd, "covers") for root in listed]
    # The quoted parse keeps a `$` the shell fills in (`sed "r $(echo x)"`, `sed "r $D/x"`) apart from one the
    # program's own quotes keep: judge the path that way when both parses found the same paths.
    paired = len(other.literal) == len(program.literal)
    for i, path in enumerate(program.literal):
        quoted = other.literal[i] if paired else ""
        live = paired and re.search(r"\$(?=[A-Za-z_{(])", quoted) is not None
        if program.home and re.match(r"~(?:/|$)", path):  # jq's own `~`: HOME, as the gate expands it
            out.append(("~" + _shield_single(path[1:]), where, "file"))
            continue
        out.append(("".join(_SHIELD.get(c, c) for c in quoted) if live else _shield_single(path), where, "file"))
    out += [(_shield_single(folder), where, "folder") for folder in program.folders]  # opendir, @INC, chdir
    if re.fullmatch(r"perl[0-9.]*", name):  # PERL5LIB / PERLLIB put folders in @INC too
        assigned = _prefix_assignments(stripped)
        for var in ("PERL5LIB", "PERLLIB"):
            for value in [assigned[var]] if var in assigned else _STATE["vars"].get(var, []):
                folders = [part for part in value.split(":") if part]
                out += [(folder, where, "folder") for folder in folders]
                out += [(f"{folder.rstrip('/')}/{_shield_single(f)}", where, "file") for folder in folders
                        for f in program.requires]  # fmt: skip
    for env_name in program.environ:
        value = _prefix_assignments(stripped).get(env_name)
        out.append((_shield_single(value) if value is not None else f"${{{env_name}}}", where, "file"))
    # A glob a program matches is a glob (``glob.glob("kn*/*.md")``); nothing else in its text is.
    out += [(_shield_spelled(path, live), where, how) for path, how, live in program.spelled]
    if program.built:
        out.append((PROGRAM_PATH, where, "file"))
    if program.links_built or other.links_built:
        out.append(("", where, "deny"))  # a symbolic link it builds at run time: where it points can't be judged
    if interpreter and program.operands and program.script is None:
        out += _unread_operands(program, other, stripped, where, oldpwd)
    count = _kb_edit_count(program, other, where, oldpwd) if program.writes_something else None
    if (
        count is not None
        and any(_judge_read(word, at, how, oldpwd) == KB_READ for word, at, how in out)
        and _edit_alone(program, other, interpreter, out, where, oldpwd)
    ):
        kb, outside, unplaced = count
        # an edit of KB notes: recorded, not judged as a read
        prints = int(program.prints or other.prints)
        return [(f"{kb or (0 if unplaced else 1)}:{outside}:{unplaced}:{prints}", where, "kb_edit")]
    if program.unaccounted or (other.unaccounted and not interpreter):
        out.append(("", where, "deny"))
    elif program.opaque and re.search(r"knowledge[-_]base|action-items/context", _STATE.get("command", segment)):
        out.append(("", where, "deny"))  # `python3 -c "$(…knowledge-base…)"`: a program the shell builds
    return out


# What may run before a script of Scout's own in the same command, and it still be trusted (_bare_run): nothing that
# writes a file, sets the environment or runs a program.
_TRUST_PRIOR = frozenset(
    {"cd", "pushd", "popd", "true", ":", "echo", "printf", "test", "[", "[[", "pwd", "date", "sleep", "head", "tail",
     "cut", "uniq", "wc", "tr", "grep", "egrep", "rg", "cat", "jq", "ls", "basename", "dirname", "=",
     "for", "do", "done", "while", "until", "if", "then", "else", "elif", "fi", "case", "esac", "in", "{", "}", "!"}
)  # fmt: skip
# A command that may set the environment a trusted script would run in, read as text (_bare_run).
_SETS_ENV = re.compile(
    r"\b(?:PYTHON\w*|PATH|LD_\w+|DYLD_\w+|HOME|XDG_\w+)=|\b(?:export|env|source|alias)\b|(?:^|[;&|(\s])\.\s"
)
# Scout's own commands, which may run before it too: the vault's protected runner files that pick the engine.
_TRUST_PRIOR_SCOUT = re.compile(r"(?:\.?/?(?:[^\s]*/)?scripts/|[^\s]*/bin/)?(?:scoutctl|scout-tz\.sh)")
# The environment a prefix may not set for a trusted script: what decides the code Python loads.
_LOADS_CODE = re.compile(r"PYTHON\w*|PATH|LD_\w+|DYLD_\w+|HOME|XDG_\w+")


# A runner that starts the program as it is, with nothing loaded or set: a time limit, a priority, a timer
# (_bare_run). `nohup` is no runner here: the gate denies starting anything detached. `env`, `uv run`, `sudo` and
# the like set what runs, and aren't.
_RUNNER_FLAGS = {
    "timeout": re.compile(r"-[vk]|-[ks]\S+|-s|--(?:preserve-status|foreground|verbose|kill-after=\S+|signal=\S+)"),
    "nice": re.compile(r"-n|-n?-?\d+|--adjustment=-?\d+"),
    "time": re.compile(r"-p"),
}
_RUNNER_VALUE = {"timeout": {"-k", "-s"}, "nice": {"-n"}}  # flags whose value is the next word


def _past_runner(lead: list[str]) -> list[str]:
    """``lead`` past one runner prefix (_RUNNER_FLAGS) and its own arguments: `timeout 60 python3 x.py` -> `python3
    x.py`. Anything it doesn't know stays, so the run isn't bare."""
    if not lead or lead[0] not in _RUNNER_FLAGS:
        return lead
    flags, rest = _RUNNER_FLAGS[lead[0]], lead[1:]
    while rest and flags is not None and rest[0].startswith("-"):
        if not flags.fullmatch(rest[0]):
            return lead
        takes = rest[0] in _RUNNER_VALUE.get(lead[0], set())
        rest = rest[2:] if takes else rest[1:]
    if lead[0] == "timeout":  # its duration
        if not rest or not re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", rest[0]):
            return lead
        rest = rest[1:]
    return rest


def _bare_run(
    other: OtherReads,
    stripped: _Stripped,
    words: list[str],
    segment: str,
    stdin: list[str],
    fed: str | None,
    *,
    redirected: bool,
    where: str = "",
) -> bool:
    """Whether an interpreter runs its script file as nothing but `python3 <script> args`: the only shape a script of
    Scout's own is trusted in (scout.kb.trusted_scripts). Not with an interpreter flag, a prefix (`env`, `uv run`) or
    an environment that picks the code Python loads (`PYTHONPATH`, `PYTHONSTARTUP`, `PYTHONUSERBASE`…); not fed
    anything on stdin (a here-document, a here-string, a pipe, `< file`: `-i` would run it); not with a substitution
    the shell runs first; not inside another command (`bash -c`); and not after a part of the same command that may
    have written the script or a module beside it: anything but `cd`, `echo`, a read-only filter, Scout's own
    commands and scripts, or one of those writing the script, a module, or a file in the script's folder."""
    from scout.kb import raw_read

    if not other.script_bare or stdin or fed is not None or stripped.fed or redirected:
        return False
    if re.search(r"\$\(|`|<\(|>\(", segment) or SUBST in segment or any(SUBST in w for w in words):
        return False  # a substitution the shell runs first
    if _STATE.get("depth_now", 0) and _SETS_ENV.search(_STATE.get("command", "")):
        return False  # inside a loop, a group or `bash -c`, where something may have set what Python reads
    if any(_LOADS_CODE.fullmatch(name) for name, _value in stripped.assignments):
        return False
    lead = [w for w in words if not re.fullmatch(r"[A-Za-z_]\w*=.*", w)]
    while lead and lead[0] in ("do", "then", "else", "elif", "{", "!", "("):  # a loop's or a group's body
        lead = lead[1:]
    lead = _past_runner(lead)
    if not lead or raw_read.program_name(raw_read._command_name(lead[0])) != raw_read.program_name(
        raw_read._command_name(stripped.words[0])
    ):
        return False  # a prefix runs it: `env`, `nice`, `uv run`, `sudo`
    return _left_alone(other.script or "", where)


def _left_alone(script_word: str, where: str) -> bool:
    """Whether no earlier part of the command may have written a script or a module beside it: each is `cd`, `echo`,
    a read-only filter, Scout's own commands and scripts, or one of those writing neither the script, a module, nor a
    file in the script's folder."""
    script = posixpath.normpath(_into(where, script_word))
    folder = posixpath.dirname(script)

    def harmless(target: str) -> bool:
        target = posixpath.normpath(target)
        module = re.search(r"\.(?:py[cdow]?|pth|so)$", target) is not None
        return not (target == script or posixpath.dirname(target) == folder or module)

    return all(
        (name in _TRUST_PRIOR or name in (TRUSTED_SCRIPT, VAULT_SCRIPT_RUN) or _TRUST_PRIOR_SCOUT.fullmatch(name))
        and not sets_code
        and all(harmless(t) for t in targets)
        for name, targets, sets_code in _STATE.get("prior", [])
    )


# The flag that hands each interpreter its program as text (a run script's text is judged as that program).
_INLINE_FLAG = {"python": "-c", "ruby": "-e", "js": "-e", "php": "-r", "lua": "-e", "r": "-e"}
_SCRIPT_TEXT_MARK = "\0script-text\0"


def _run_script_inline(
    name: str,
    args: list[str],
    script: str,
    stdin: list[str],
    segment: str,
    words: list[str],
    where: str,
    oldpwd: str | None,
) -> OtherReads | None:
    """A run's own script (outside the vault and the plugin) as the program it is: its text, read now (the gate's
    SCRIPT_TEXT), in place of the file (`python3 /tmp/x.py N` judged as `python3 -c '<its text>' N`), so a send,
    a copy out or a link in it is judged as one would be inline. None (the run is recorded, its operands too) when
    the gate can't read it, when a part of the command before it may have written it (it holds what that wrote,
    not what's there now), or for an interpreter whose program can't be given as text."""
    from scout.kb import raw_read
    from scout.kb.other_reads import other_reads
    from scout.kb.program_reads import _lang

    program = raw_read.program_name(name)
    flag = "-e" if re.fullmatch(r"perl[0-9.]*", program) else _INLINE_FLAG.get(_lang(program))
    if flag is None or name in ("deno", "bun") or script not in args:
        return None
    if SUBST in segment or any(SUBST in w for w in words) or re.search(r"\$\(|`|<\(|>\(", segment):
        return None  # a substitution the shell runs first may write it
    if not _left_alone(script, where):
        return None
    text = _judge_read(script, where, SCRIPT_TEXT, oldpwd)
    if text is None or not text.startswith(_SCRIPT_TEXT_MARK):
        return None
    at = args.index(script)
    return other_reads(name, [*args[:at], flag, text[len(_SCRIPT_TEXT_MARK) :], *args[at + 1 :]], stdin)


def _copies_out(other: OtherReads, where: str, oldpwd: str | None, writes: list[str]) -> bool:
    """Whether a script of Scout's own given a KB note may write what it read outside the KB: another operand that
    names a path outside it (`render.py <note> docs/out.html`), or its output sent to a file outside it."""
    operands = []
    for word, _how in other.reads:
        if word == other.script:
            continue
        operands.append(word.split("=", 1)[1] if word.startswith("-") and "=" in word else word)
    in_kb = [_judge_read(w, where, "dest", oldpwd) == KB_READ for w in operands]
    if not any(in_kb):
        return False
    for word, kb in zip(operands, in_kb, strict=True):
        if not kb and not word.startswith("-") and ("/" in word or re.search(r"\.\w{1,8}$", word)):
            return True
    return any(
        w not in ("/dev/null", "/dev/stdout", "/dev/stderr")
        and not re.fullmatch(r"&?\d+-?|&-", w)  # `2>&1`: a descriptor, not a file
        and _judge_read(_shield_single(w), where, "dest", oldpwd) != KB_READ
        for w in writes
    )


def _names_what_runs_guard(text: str) -> bool:
    """Whether a command names git, a KB path or a file that decides Scout's checks: what a process a program builds
    at run time may be (live_run.BUILT_COMMAND)."""
    from scout.kb import hook_paths

    if re.search(r"(?<![\w.-])git(?![\w-])", text) or re.search(r"knowledge[-_]base|action-items/context", text):
        return True
    return hook_paths.protected_token(text) is not None


_MOVERS = ("mv", "gmv", "ln", "gln", "link", "glink")
_GLOB_PART = re.compile(r"[*?\[$]")
# zsh's own patterns, which Python's fnmatch doesn't read: `<1-9>`/`<->`, `(a|b)`, `^x`, `x~y`, `x#`.
_ZSH_PATTERN = re.compile(r"<\d*-\d*>|[()|^~#]")
_BRACKETS = re.compile(r"\[[^\]]*\]")


def _as_fnmatch(word: str) -> str:
    """A path component as the shell matches it, for fnmatch: a quoted glob character (shielded) is itself, and
    zsh's ``[^…]`` is ``[!…]``."""
    out = []
    for i, c in enumerate(word):
        plain = UNSHIELD.get(c)
        if plain is not None:
            out.append(f"[{plain}]" if plain in "*?[" else plain)
        elif c == "^" and i and word[i - 1] == "[":
            out.append("!")
        else:
            out.append(c)
    return "".join(out)


def _part_may_match(word: str, name: str) -> bool:
    """Whether one path component as the command spells it may name the same entry as another: equal, or a glob
    (``d*``, ``[st]``, ``[^e]``) one of them matches. Two globs, a zsh-only pattern, or a ``$`` the gate couldn't
    fill in, may match anything. A component is also taken as written (``[b]`` for a folder named so), since a
    backslashed glob character (``\\[b\\]``) reaches here bare. Both are compared as the case-insensitive disk does
    (``S`` names ``s``), and a POSIX class (``[[:alpha:]]``), which fnmatch can't read, may match anything."""
    import fnmatch

    from scout.kb import raw_read

    word, name = raw_read.fold(word), raw_read.fold(name)
    if word == name or _unshield(word) == _unshield(name):
        return True
    glob_word, glob_name = _GLOB_PART.search(word), _GLOB_PART.search(name)
    if glob_word and glob_name or "$" in word or "$" in name:
        return True
    if glob_word or glob_name:
        pattern, text = (word, name) if glob_word else (name, word)
        if "[:" in pattern or _ZSH_PATTERN.search(_BRACKETS.sub("", pattern)):
            return True
        return fnmatch.fnmatchcase(_unshield(text), _as_fnmatch(pattern))
    return bool(re.search(r"[<(]", word) and _ZSH_PATTERN.search(word))  # `<1-9>`, `(s|x)`, with no `*?[`


def _planted_depth(path: str, root: str) -> int | None:
    """Where ``path`` lies from the planted folder ``root``, component by component, globs matched: how many levels
    below it (0 for the folder itself), minus how many above it for an ancestor, None for neither. A zsh ``**`` may
    be any number of folders: from there on, ``path`` is taken to be below ``root``."""
    parts = [p for p in posixpath.normpath(path).split("/") if p]
    under = [p for p in posixpath.normpath(root).split("/") if p]
    deep = next((i for i, p in enumerate(parts) if "**" in p), None)
    if deep is not None:
        parts = parts[:deep]
    shared = min(len(parts), len(under))
    if not all(_part_may_match(parts[i], under[i]) for i in range(shared)):
        return None
    if deep is not None:
        return max(len(parts) - len(under), 0)
    return len(parts) - len(under)


# What `find -exec` or `fd -x` may run on a name it found without opening it or what a link there points to.
_NAME_ONLY = {"rm", "rmdir", "unlink", "echo", "printf", "true", "false", "test", "[", "touch", "chmod"}


def _moved(how: str, mover: bool) -> str:
    """How an ``mv``/``ln`` source is judged: what it moves or links whole is MOVED, no read of Scout's secrets."""
    return MOVED if mover and how == "covers" else how


def _runs_on_found(name: str, args: list[str]) -> bool:
    """Whether ``find``/``bfs`` (``-exec``, ``-execdir``, ``-ok``, ``-okdir`` with ``{}``) or ``fd`` (``-x``,
    ``-X``) runs a command on what it finds that may read it, links and all (``-exec cp -RL {} docs/c \\;``):
    anything but ``rm``, ``echo`` and the like. A command the gate can't pick out counts."""
    from scout.kb import raw_read

    if name not in ("find", "bfs", "fd"):
        return False
    plain = [a.strip("\"'\\") for a in args]
    i = 0
    while i < len(args):
        if name == "fd":
            starts = raw_read._fd_exec_starts(args[i])
            if starts and plain[i] not in ("-x", "-X", "--exec", "--exec-batch"):
                return True  # `-xcat`, `--exec=cat`: a command inside the flag's own word
        else:
            starts = plain[i] in _FIND_EXEC
        if not starts:
            i += 1
            continue
        end = next((j for j in range(i + 1, len(args)) if plain[j] in (";", "+")), len(args))
        command = args[i + 1 : end]
        run = raw_read._strip(command).words
        program = raw_read._command_name(run[0]) if run else ""
        if (name == "fd" or any("{}" in w for w in command)) and program not in _NAME_ONLY:
            return True
        i = end + 1
    return False


def _below_planted(path: str, *, whole: bool = False) -> bool:
    """Whether ``path`` reaches into a folder an earlier part of this command made unknown (PLANTED): in it, a glob
    that may name it or what's in it, or (``whole``: a recursive read, a copy or an archive of a folder) one of its
    ancestors. One of this segment's mv/ln sources (:func:`_moves_planted`) isn't: where it lands inherits it."""
    if not _STATE.get("planted"):
        return False
    norm = posixpath.normpath(path)
    if norm in _STATE.get("planted_moved", {}).get(_STATE.get("depth_now", 0), ()):
        return False
    for root in _STATE["planted"]:
        depth = _planted_depth(norm, root)
        if depth is not None and (depth >= 0 or whole):
            return True
    return False


def _moves_planted(other: OtherReads, name: str, where: str, oldpwd: str | None) -> None:
    """An mv or ln (hard or symbolic) of a planted folder, of an entry at its top or of a folder above it is no read
    of what's in it: allowed, and where it lands is unknown for the rest of the command instead (with the path from
    the source down to the planted folder, for an ancestor), so a later read through it is denied as one below the
    folder would be (``mv s/x.md y.md && cat y.md``, ``ln -s s/x y; cat y``, ``mv s t; cd t; cat x``, ``mv w z; cat
    z/x/y/…``). A symbolic link's source is judged from the link's folder as well as the command's (other_reads gives
    both), and a link reads nothing, so one to anything in a planted folder only plants where it lands. A move or hard
    link of anything deeper is judged as the read it is, as is a copy's source."""
    from scout.kb import raw_read

    if raw_read.program_name(name) not in _MOVERS or not _STATE.get("planted"):
        return
    symbolic = bool(other.trees)  # other_reads gives a symbolic link's sources, each way it resolves, as trees
    words = [word for word, _how in other.reads]
    derived = {
        w
        for w in words
        for u in words
        for d in other.dests
        if w != u and w in (posixpath.join(d, u), posixpath.join(posixpath.dirname(d), u))
    }
    sources = [w for w in words if w not in derived]
    exempt: set[str] = set()
    landed: list[tuple[str, str]] = []  # (the source as resolved, the path from it down to the planted folder)
    for word in words:
        for alt in _substitute(word):
            src = posixpath.normpath(_into(where, alt))
            for root in _STATE["planted"]:
                depth = _planted_depth(src, root)
                if depth is None or (depth > 1 and not symbolic):
                    continue
                exempt.add(src)
                below = "/".join([p for p in posixpath.normpath(root).split("/") if p][depth:]) if depth < 0 else ""
                landed.append((src, below))
    if not landed:
        return
    _STATE["planted_moved"].setdefault(_STATE.get("depth_now", 0), set()).update(exempt)
    for dest in other.dests or ["."]:
        into_dir = len(sources) > 1 or dest.endswith("/") or _judge_read(dest, where, IS_DIR, oldpwd) == IS_DIR
        for alt in _substitute(dest):
            landing = posixpath.normpath(_into(where, alt))
            for src, below in landed:
                at = posixpath.join(landing, posixpath.basename(src)) if into_dir else landing
                _plant_later([posixpath.join(at, below) if below else at])


def _operand_planted(args: list[str], where: str) -> bool:
    """Whether an interpreter is handed a path in a folder this command made unknown, or above one: its program may
    read, copy or move it (``perl -e 'rename shift, shift' s/t d``) in ways the gate doesn't model, so it is taken
    as a read of what's there. Words that can't be a path (an option, program text) are skipped."""
    if not _STATE.get("planted"):
        return False
    for word in args:
        if word.startswith("-") or re.search(r"[\s;(){}'\"`=,]", word):
            continue
        if any(_below_planted(_into(where, alt), whole=True) for alt in _substitute(word)):
            return True
    return False


def _plants(other: OtherReads, where: str, oldpwd: str | None) -> bool:
    """Whether a command plants a link into or above the KB (scout.kb.planted_links): a folder it copies or links
    whole, or an archive it extracts, holding one. One the gate can't look through makes where it lands unknown."""
    for tree in other.trees:
        verdict = _judge_read(tree, where, TREE, oldpwd)
        if verdict == PLANTED:
            _plant_later([posixpath.normpath(_into(where, d)) for d in other.dests or ["."]])
        elif verdict is not None:
            return True
    for archive, dest in other.archives:
        landing = posixpath.normpath(_into(where, dest or "."))
        word = "-" if archive == "-" else archive
        verdict = PLANTED if word == "-" else _judge_read(f"{word}\0{landing}", where, ARCHIVE, oldpwd)
        if verdict == PLANTED:
            _plant_later([landing])
        elif verdict is not None:
            return True
    return False


def _brace_words(args: list[str]) -> list[str]:
    """``args`` after the shell's brace expansion (``mv {knowledge-base/a.md,docs/}``: two words, a source and a
    target). A quoted brace is shielded, so stays."""
    from scout.kb import raw_read

    out: list[str] = []
    for word in args:
        out += raw_read.brace_expand(word) or [word]
    return out


def _fed_operands(args: list[str], stripped: _Stripped, fed: str | None, words: list[str]) -> list[str]:
    """``args`` with what ``xargs`` feeds the command put in: the paths an ``echo``/``printf`` prints, the folders a
    lister lists, after the words (``xargs mv -t docs``) or where ``-I``'s marker is (``xargs -I{} mv {} docs``);
    input from a command the gate can't follow is :data:`UNSEEN_INPUT`."""
    if not stripped.fed:
        return args
    names, listed = _fed_sources(fed)
    given = names or listed or [UNSEEN_INPUT]
    marker = _replace_string([_unshield(w) for w in words])
    if marker is not None and not any(marker in a for a in args):
        marker = "".join(_SHIELD.get(c, c) for c in marker)
    if marker is None or not any(marker in a for a in args):
        return [*args, *given]
    return [a.replace(marker, n) for a in args for n in (given if marker in a else [""])]


def _after_shell(words: list[str], kept: int) -> bool:
    """Whether the command a segment's prefixes leave (its last ``kept`` words) is a file a shell runs: the word
    before it, past the shell's own flags (``-e``, ``-o pipefail``), is ``sh``, ``bash``, ``zsh``…"""
    from scout.kb import raw_read

    lead = words[: len(words) - kept]
    i = len(lead) - 1
    while i >= 0 and (lead[i].startswith(("-", "+")) or (i > 0 and lead[i - 1] in ("-o", "-O", "+o", "+O"))):
        i -= 1
    return i >= 0 and raw_read.program_name(raw_read._command_name(lead[i])) in _SHELLS


def _shell_script_run(script: str, operands: list[str], where: str, oldpwd: str | None) -> list[tuple[str, str, str]]:
    """A shell running a script file: the file is read (one in the KB is a KB read). Handed a KB note, a run's own
    script (outside the vault and the plugin) is recorded as one, and the note as its operand, as a Python one is:
    what it does with the note isn't in the command. DENY_UNRESOLVED_READS or DENY_INTERPRETER_KB_EDITS denies it."""
    out = [(script, where, "file")]
    kb = [o for o in operands if _judge_read(o, where, "dest", oldpwd) == KB_READ]
    if kb:
        verdict = _judge_read(script, where, SCRIPT_PLAIN, oldpwd)
        if verdict == RUN_SCRIPT_RUN:
            out += [(o, where, SCRIPT_OPERAND) for o in kb]
        elif verdict not in (None, VAULT_SCRIPT_RUN):
            out.append((script, where, SCRIPT_PLAIN))  # denied (DENY_UNRESOLVED_READS)
    return out


def _unread_operands(
    program: OtherReads, other: OtherReads, stripped: _Stripped, where: str, oldpwd: str | None
) -> list[tuple[str, str, str]]:
    """A program handed KB notes it doesn't read in its text: each is recorded (SCRIPT_OPERAND: a module it imports
    may read it), and the program denied when it imports a module that isn't in the standard library from a folder
    the run may have written: the folder it runs in, or PYTHONPATH's (`cd /tmp && python3 -c 'import m' $OLDPWD/N`,
    `PYTHONPATH=/tmp python3 -c 'import m' N`)."""
    kb = [o for o in program.operands if _judge_read(o, where, "dest", oldpwd) == KB_READ]
    if not kb:
        return []
    if program.imports:
        folders: list[str] = []
        if not program.no_env_path:
            assigned = _prefix_assignments(stripped)
            values = [assigned["PYTHONPATH"]] if "PYTHONPATH" in assigned else _STATE["vars"].get("PYTHONPATH", [])
            folders += [part for value in values for part in value.split(":") if part]
        if not program.no_local_path:
            folders.append(".")
        for folder in folders:
            for module in program.imports:
                if _judge_read(posixpath.join(folder, module), where, MODULE, oldpwd) == KB_READ:
                    return [("", where, "deny")]  # a module the run may have written, handed a KB note
    read = {w for w, _how in [*other.reads, *program.reads]}
    return [(o, where, SCRIPT_OPERAND) for o in kb if o not in read]


def _edit_alone(
    program: OtherReads,
    other: OtherReads,
    interpreter: bool,
    out: list[tuple[str, str, str]],
    where: str,
    oldpwd: str | None,
) -> bool:
    """Whether a program that writes KB notes does nothing else the edit could hide (an edit is recorded, never
    judged as a read, so this is judged first): it sends nothing over the network, runs no code it builds and no
    command, makes no link, has no text naming the KB that the scan didn't judge as a path, and reads in the KB
    only the files it writes back (an operand it rewrites, a path it writes, the notes a listing it writes back
    lists). Anything else is judged as the read it is: `open(p, "w").write(t); urlopen(u, data=t)` sends a note."""
    if program.sends or program.evals or program.links or program.links_built or program.runs_built:
        return False
    if program.programs or other.programs or program.opaque or other.opaque:
        return False
    if program.unaccounted or (other.unaccounted and not interpreter):
        return False

    def at(path: str, base: str) -> str:
        return posixpath.normpath(path if path.startswith(("/", "~")) else posixpath.join(base, path))

    written = {at(w, where) for w in [*program.writes, *other.writes]}
    if program.operand_writes or program.argv_writes or other.operand_writes or other.argv_writes:
        written |= {at(_unshield(w), where) for w, _how in other.reads}
    # a copy that lands in the KB keeps what it read there (`shutil.copy(<note>, <note>)`, as `cp` within the KB is)
    written |= {
        at(src, where)
        for src, dst in [*program.copies, *other.copies]
        if _judge_read(dst, where, "dest", oldpwd) == KB_READ
    }
    for word, base, how in out:
        if how in ("deny", BUILT_COMMAND):
            return False
        if _judge_read(word, base, how, oldpwd) == KB_READ and not _written_back(at(_unshield(word), base), written):
            return False  # a KB file it reads and doesn't write back: what it read may go anywhere
    return True


def _written_back(path: str, written: set[str]) -> bool:
    """Whether a path a program reads is one it writes, or below a folder whose listed files it writes back
    (``for f in glob.glob("kb/x/*.md"): open(f, "w")…`` writes ``kb/x``'s notes)."""
    return path in written or any(path.startswith(w.rstrip("/") + "/") for w in written)


def _kb_edit_count(  # noqa: PLR0911 - one case each
    program: OtherReads, other: OtherReads, where: str, oldpwd: str | None
) -> tuple[int, int, int] | None:
    """How many KB files a program that edits files writes, how many files outside the KB it edits in place
    alongside them, and how many it writes where the gate can't place (1 for any: a path built at run time); None
    when it writes outside the KB in a way an edit doesn't. Each file is judged where it lands (``..``, a symlink):
    the paths its text writes, and its operands when it rewrites them in place. Every one must be in the KB, or be a
    file it reads and writes back (an edit in place, ``s = open(p).read(); open(p, "w").write(s.replace(…))``) when
    all it reads is spelled out and each KB file it reads it writes back too: one it reads in the KB and doesn't
    write is a copy out. A path it builds alongside a known edit is recorded with it ("record now":
    DENY_INTERPRETER_KB_EDITS denies it), unless its folder is spelled outside the KB; one with no known edit, or a
    write to one of several operands when one is outside the KB, is a copy out."""
    for start in program.writes_pre:  # a path it builds in a folder it spells: outside the KB, what it read lands there
        folder = start.rstrip("/") if start.endswith("/") else posixpath.dirname(start)
        if folder and _judge_read(_shield_single(folder), where, "dest", oldpwd) != KB_READ:
            return None
    unplaced = 1 if program.writes_built else 0
    if unplaced and not (program.writes or program.operand_writes or program.argv_writes):
        return None  # only a path it builds: no edit the gate can see, and what it read may land there
    if program.argv_writes:  # it writes to one of its operands, which one isn't in the program
        ops = [_judge_read(word, where, "dest", oldpwd) == KB_READ for word, _how in other.reads]
        if not ops or not all(ops):
            return None  # an operand outside the KB may be where it writes what it read in it: a copy out
    if program.operand_writes or program.argv_writes:  # `perl -pi`, `ruby -i`: it rewrites each operand in place
        if any(_judge_read(_shield_single(w), where, "dest", oldpwd) != KB_READ for w in program.writes):
            return None  # and writes a file outside the KB by name: what it read may land there
        ops = [_judge_read(word, where, "dest", oldpwd) == KB_READ for word, _how in other.reads]
        if all(ops):
            return len(program.writes) + len(ops), 0, unplaced
        if program.built or program.spelled or program.unaccounted or program.writes:
            return None
        rewritten = {posixpath.normpath(posixpath.join(where, w)) for w, _how in other.reads}
        kb_reads = [p for p in program.literal if _judge_read(_shield_single(p), where, "file", oldpwd) == KB_READ]
        if any(posixpath.normpath(posixpath.join(where, p)) not in rewritten for p in kb_reads):
            return None  # a KB file it reads and doesn't rewrite: a copy out into the others
        return sum(ops), len(ops) - sum(ops), unplaced
    in_kb = [_judge_read(_shield_single(w), where, "dest", oldpwd) == KB_READ for w in program.writes]
    if all(in_kb):
        return len(in_kb), 0, unplaced
    if program.built or program.spelled or other.reads or program.unaccounted:
        return None  # reads it doesn't spell out: what it writes outside the KB may be what it read there

    def at(path: str) -> str:
        return posixpath.normpath(path if path.startswith("/") else posixpath.join(where, path))

    read = {at(p) for p in program.literal}
    written = {at(w) for w in program.writes}
    if any(not kb and at(w) not in read for w, kb in zip(program.writes, in_kb, strict=True)):
        return None  # a write outside the KB of a file it doesn't read
    kb_reads = [p for p in program.literal if _judge_read(_shield_single(p), where, "file", oldpwd) == KB_READ]
    if any(at(p) not in written for p in kb_reads):
        return None  # a KB file it reads and doesn't write back: a copy out
    return sum(in_kb), len(in_kb) - sum(in_kb), unplaced


# How many ways one sender's words are filled in (a variable with several values, each line `xargs -I` gives it).
_MAX_SENDER_FORMS = 16
_WHOLE_REF = re.compile(r"\$(?:\{([A-Za-z_]\w*)(?:\[[@*]\])?\}|([A-Za-z_]\w*))")
# The variables that move the config file a sender reads options from (`~/.curlrc`, `~/.wgetrc`).
_SENDER_CONFIG_VARS = {
    "curl": ("CURL_HOME", "XDG_CONFIG_HOME", "HOME"),
    "curlie": ("CURL_HOME", "XDG_CONFIG_HOME", "HOME"),
    "wget": ("WGETRC", "SYSTEM_WGETRC", "HOME"),
    "wget2": ("WGET2RC", "WGETRC", "XDG_CONFIG_HOME", "HOME"),
}


def _sender_targets(
    name: str, stripped: _Stripped, cwd: str, fed: str | None, words: list[str]
) -> list[tuple[str, str, str]]:
    """What a program that sends files (:data:`scout.kb.other_reads.SENDERS`) reads, as ``_kb_read`` targets. Its
    words are judged as the program gets them: the command's own variables and arrays put in first, since the
    syntax that names a file may be in one (``D=@note; curl -d "$D"``, ``args=(-d @note); curl "${args[@]}"``),
    and what ``xargs`` feeds it put where xargs puts it (``… | xargs -I% curl -T %``)."""
    from scout.kb.network_reads import network_reads

    where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
    args = stripped.words[1:]
    roots: list[str] = []
    forms = [args]
    if stripped.fed:
        names, roots = _fed_sources(fed)
        given = names or [UNSEEN_INPUT]
        marker = _replace_string([_unshield(w) for w in words])
        if marker is None:
            forms = [[*args, *given]]
        else:  # each input line goes where the marker is, quoted or not
            quoted = "".join(_SHIELD.get(c, c) for c in marker)
            forms = [[a.replace(marker, n).replace(quoted, n) for a in args] for n in given[:_MAX_SENDER_FORMS]]
    out: list[tuple[str, str, str]] = []
    for form in forms:
        for filled in _sender_filled(form):
            found = network_reads(name, filled)
            if found is not None:
                out += _sent_targets(found, where, cwd, roots)
    # A config file the command points the sender at (`CURL_HOME=/tmp/h curl …`) holds options it doesn't show,
    # as `curl -K /tmp/cfg` does; `curl -q` reads none.
    moved = [v for v in _SENDER_CONFIG_VARS.get(name, ()) if v in _prefix_assignments(stripped) or v in _STATE["vars"]]
    if moved and not (name in ("curl", "curlie") and args[:1] in (["-q"], ["--disable"])):
        out.append((PROGRAM_PATH, where, "file"))
    return list(dict.fromkeys(out))


def _sender_filled(args: list[str]) -> list[list[str]]:
    """``args`` with the command's own variables put in. A word that is one variable is that variable's words:
    an array's (``"${args[@]}"``), and a value with spaces both whole and split, since only its quotes say which."""
    noted: dict[str, tuple[str, list[str]]] = _STATE["words"]
    out: list[list[str]] = [[]]
    for arg in args:
        m = _WHOLE_REF.fullmatch(arg)
        kind, values = noted.get(m[1] or m[2], ("", [])) if m is not None else ("", [])
        if kind == "literal" and len(values) == 1 and re.search(r"\s", values[0].strip()):
            choices = [values[0].split(), *([v] for v in _substitute(arg) if v != arg)]
        else:
            choices = [[v] for v in _substitute(arg)]
        out = [o + c for o in out for c in choices][:_MAX_SENDER_FORMS]
    return out


def _sent_targets(found: Any, where: str, cwd: str, roots: list[str]) -> list[tuple[str, str, str]]:
    """A sender's reads (an :class:`scout.kb.other_reads.OtherReads`) as ``_kb_read`` targets: the words the
    shell hands it, the paths it opens as written (a ``$`` the shell fills in still live), and
    :data:`PROGRAM_PATH` for what the command doesn't show. A file ``xargs`` took from a lister is any file
    under ``roots``."""
    out: list[tuple[str, str, str]] = []
    paths = [(word, how) for word, how in found.reads]
    paths += [("".join(_SHIELD.get(c, c) for c in path), "file") for path in found.literal]
    for word, how in paths:
        if roots and UNSEEN_INPUT in word:
            out += [(root, cwd, "covers") for root in roots]
        else:
            out.append((word, where, how))
    if found.built:
        out.append((PROGRAM_PATH, where, "file"))
    return out


def _sender_stdin_read(
    words: list[str], segment: str, strings: list[str], fed: str | None, cwd: str, oldpwd: str | None, depth: int
) -> str | None:
    """A sender that takes what to send from its stdin (``curl -K -``, an sftp session): judge the text the
    command feeds it (a here-document, a here-string, an ``echo`` or ``printf`` piped in), the files it names
    and the commands it runs. Text from any other pipe is unresolved."""
    from scout.kb import raw_read
    from scout.kb.network_reads import fed_reads, takes_stdin_commands
    from scout.kb.other_reads import SENDERS

    stripped = raw_read._strip(words)
    if not stripped.words:
        return None
    name, args = raw_read._command_name(stripped.words[0]), [_unshield(w) for w in stripped.words[1:]]
    if name not in SENDERS:
        return None
    texts: list[str] = []
    if name in ("curl", "curlie") and any(a.endswith(_PROCESS_FD) for a in args):
        # `curl -K <(echo …)`: the config is what the process substitution prints, as stdin's would be.
        for body in _STATE["procsubs"]:
            texts += _printed_texts(body) or []
        args = [a[: -len(_PROCESS_FD)] + "-" if a.endswith(_PROCESS_FD) else a for a in args]
    if not takes_stdin_commands(name, args):
        return None
    where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
    texts += [*_segment_bodies(segment), *strings]
    if not texts and fed is not None:
        texts += _printed_texts(fed) or _printed_texts(_STATE["fed_group"] or "") or []
        texts += _segment_bodies(fed)
        if not texts:
            return _judge_read(PROGRAM_PATH, where, "file", oldpwd)
    for text in texts:
        found = fed_reads(name, args, _unshield(text))
        assert found is not None  # takes_stdin_commands said so
        for word, folder, how in _sent_targets(found, where, cwd, []):
            verdict = _judge_read(word, folder, how, oldpwd)
            if verdict is not None:
                return verdict
        for program in found.programs:
            inner = _run_escape(f"cd {shlex.quote(cwd)} && {program}" if cwd else program, depth + 1)
            if inner is not None and inner != "detach":
                return inner
    return None


_PROCESS_FD = "/dev/fd/63"  # what a `<(…)` becomes in the words (see the walk's substitutions)


def _group_before(text: str) -> str | None:
    """The ``{ … }`` or ``( … )`` group ``text`` ends with, from its opening brace; None when it ends otherwise."""
    text = text.rstrip()
    if text[-1:] not in ("}", ")"):
        return None
    opened: list[int] = []
    quote, last, i = "", (-1, -1), 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            quote = "" if c == quote else quote
            i += 1
            continue
        if c in "'\"":
            quote = c
        elif c == "\\":
            i += 1
        elif c in "{(":
            opened.append(i)
        elif c in "})" and opened:
            last = (opened.pop(), i)
        i += 1
    return text[last[0] :] if last[1] == len(text) - 1 else None


def _printed_texts(command: str) -> list[str] | None:
    """What ``command`` prints when it is only ``echo``s and ``printf``s, alone or in a ``{ …; }`` or ``( … )``
    group (``{ echo a; printf b; } | curl -K -``); None for anything else."""
    body = command.strip()
    if body[:1] in "{(" and body[-1:] in "})":
        body = body[1:-1]
    out: list[str] = []
    for piece in re.split(r"\s*(?:;|&&|\n)\s*", body):
        words = _tokens(_redirects(piece)[0]) if piece.strip() else []
        if not words:
            continue
        program = _program(words[0])
        if program == "echo":
            out.append(_unescape(" ".join(w for w in words[1:] if not re.fullmatch(r"-[neE]+", w))))
        elif program == "printf" and len(words) > 1 and words[1] != "-v":
            out.append(_printf(words[1], words[2:]) or " ".join(words[1:]))
        else:
            return None
    return out or None


def _prefix_assignments(stripped: _Stripped) -> dict[str, str]:
    """``NAME=value`` words the command puts in its own environment (``F=x awk …``, ``env F=x awk …``)."""
    return dict(stripped.assignments)


def _other_programs(words: list[str], stdin: list[str] | None = None) -> list[str]:
    """The shell commands a program in ``words`` runs (awk's ``system()``, perl's backticks, python's
    ``subprocess.run``, …), ``stdin`` the programs it would read there."""
    from scout.kb import raw_read
    from scout.kb.other_reads import other_reads

    strip = raw_read._strip(words)
    stripped = strip.words
    if not stripped:
        return []
    name = raw_read._command_name(stripped[0])
    other = other_reads(name, stripped[1:], stdin or [])
    programs = other.programs if other is not None else []
    if name == "rsync" and not programs:
        # Its remote shell from the environment: `RSYNC_RSH=… rsync`, `env RSYNC_RSH=…`, an earlier export.
        given = dict(strip.assignments).get("RSYNC_RSH")
        programs = [given] if given else list(_STATE["vars"].get("RSYNC_RSH") or [])
    return programs


# Readers that, handed no path, read the folder they run in.
_FOLDER_DEFAULT_READERS = frozenset({"ls", "find", "tree", "du", "rg", "fd", "ag", "ack", "exa", "eza", "lsd"})


def _reads_its_folder(name: str, args: list[str]) -> bool:
    from scout.kb import raw_read

    return name in _FOLDER_DEFAULT_READERS or (
        name in ("grep", "egrep", "fgrep") and raw_read.reads_folders(name, args)
    )


# How a reader takes a path it's handed: "file" opens files (a folder only prints an error), "folder" also reads a
# folder (``ls``, ``grep -r``), "covers" reads every file below it (the root an xargs lister lists). "dest" is no
# read: it asks whether a copy's target is in the KB (KB_READ), and a path the gate can't work out is not.
KB_READ_HOW = (
    "file", "folder", "covers", "dest", KB_EDIT, SCRIPT, SCRIPT_PLAIN, SCRIPT_AFTER, SCRIPT_OPERAND, BUILT_COMMAND,
    TREE, ARCHIVE, IS_DIR, SCRIPT_TEXT, MODULE,
)  # fmt: skip
# _judge_read's own two, never handed to _KB_READ: "recursive" (``grep -r``, ``rg``, ``find -exec``: what the files
# below a folder hold) is the KB's "folder"; "cwd" is the folder a recursive reader given no path searches, judged
# for Scout's secrets only. Both, and "covers", count every file below the path as read (_SECRET's ``covers``).
_SECRET_COVERS = ("covers", "recursive", "cwd")
# A third: what `mv`/`ln` move or link, the KB's "covers" (a note or folder taken out of the KB), but no read of
# what it holds, so not one of Scout's secrets.
MOVED = "moved"


def _judge_read(word: str, where: str, how: str, oldpwd: str | None = None, *, whole: bool = False) -> str | None:
    """Ask _KB_READ whether reading ``word`` from ``where`` as ``how`` reads the KB; first, whether it reaches into a
    folder this command made unknown (``whole``: a recursive read that follows links or hands on what it finds,
    which an ancestor of that folder does too)."""
    from scout.kb import raw_read
    from scout.kb.hook_paths import TOO_MANY

    assert _KB_READ is not None
    expanded = raw_read.brace_expand(word)
    if expanded is None:
        return TOO_MANY
    for alt in expanded:
        for one in _substitute(_tilde_dirs(alt)):
            listed = [int(m[1]) for m in _LISTED.finditer(one)]
            if listed:  # a lister's output: every file below the folders it lists (see _LISTED)
                lists: list[list[str]] = _STATE["lists"]
                for root in (root for n in listed if n < len(lists) for root in lists[n]):
                    found = _judge_read(root, where, "covers", oldpwd)
                    if found is not None:
                        return found
                continue
            one = one.replace(ANY_NAME, "*")  # one name, any name: a glob for it is a superset
            key = "reads" if re.search(r"[*?\[$~]", one) else "literal"
            _STATE[key] += 1
            if _STATE[key] > (MAX_CHECKED_PATHS if key == "reads" else MAX_LITERAL_READS):
                return TOO_MANY
            if _STATE.get("dirs_unknown") and _DIR_STACK.match(one) and how != "dest":
                return KB_READ  # a folder on the stack a sourced script's `pushd` left: it may be the KB
            if not one.startswith(("/", "~", "$")):
                one = where + one
            planted = how not in (TREE, ARCHIVE, IS_DIR, "dest")
            if planted and _below_planted(one, whole=whole or how in ("covers", MOVED)):
                return KB_READ  # below a folder this command filled with what the gate couldn't look through
            path = _put_pwd(one, where, oldpwd)
            if path.startswith(_UNKNOWN_CWD) and how != "dest":
                # Relative to a folder the gate can't tell (a sourced script's or eval's `cd`, `$OLDPWD` after one):
                # it may be the KB, and is judged so, as `cd knowledge-base; cat x` is (review of #840, round 10).
                return KB_READ
            if how != "cwd":  # the KB's rule speaks first: a folder above the vault often holds the secrets too
                found = _KB_READ(path, {"recursive": "folder", MOVED: "covers"}.get(how, how))
                if found is not None:
                    return found
            if how in _SECRET_COVERS and _SECRET is not None:
                found = _SECRET(path, True)  # `grep -r x ~`: a folder that holds the secrets
                if found is not None:
                    return found
    return None


# The variables that choose a git call's repository and its top, when its options don't.
_GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE")


def _git_read(words: list[str], cwd: str, oldpwd: str | None = None) -> str | None:
    """Ask _GIT_READ about a git call that prints file contents (scout.kb.git_read.parse), once for each folder
    it can run in: the shell's (``cd``, ``env -C``), then each ``-C`` in turn, with the command's own variables,
    brace lists and ``$PWD`` put in. ``--git-dir``/``--work-tree`` come from its options, else from a
    ``GIT_DIR=``/``GIT_WORK_TREE=`` prefix or an earlier assignment, else (None) from the run's environment.
    The files it reads from disk (``grep -f``, ``blame --contents``, ``diff --no-index``) go to _KB_READ as a
    reader's do. A ``-C`` folder with a glob in it is one the gate can't know (unresolved)."""
    from scout.kb import git_read, raw_read
    from scout.kb.hook_paths import TOO_MANY

    assert _GIT_READ is not None
    stripped = raw_read._strip(words)
    if not stripped.words:
        return None
    head = stripped.words[0]
    if "$" in head or "`" in head:  # pragma: no cover  # defence in depth: #823's walk resolves or records $G first
        before = words[: len(words) - len(stripped.words)]
        for alt in _substitute(head)[:MAX_CHECKED_PATHS]:
            if "$" in alt or "`" in alt:
                if git_read.parse([_unshield(w) for w in stripped.words[1:]]) is not None:
                    return _GIT_READ(git_read.GitRead(sub=stripped.words[1], trees=[SUBST]), cwd)  # unresolved
                continue
            found = _git_read([*before, alt, *stripped.words[1:]], cwd, oldpwd)
            if found is not None:
                return found
        return None
    git = _git_words(stripped.words)
    if git is None:
        return None
    read = git_read.parse([_unshield(w) for w in git])
    if read is None:
        # `log -S/-G/--pickaxe-all` picks commits by the text of what it searches: an oracle on a KB note's text
        # (`log -G '^secret' -- note`). Judged as the content read it stands for, and refused unless every
        # pathspec is outside the KB (review of #817, round 7).
        plain = [_unshield(w) for w in git]
        at_ = git_read.split_global(plain)[3]
        if (
            at_ < len(plain)
            and raw_read.fold(plain[at_]) == "log"
            and any(
                w in ("--pickaxe-all", "-S", "-G") or (w[:2] in ("-S", "-G") and not w.startswith("--"))
                for w in plain[at_ + 1 :]
            )
        ):
            read = git_read.parse([*plain[: at_ + 1], "-p", *plain[at_ + 1 :]])
            if read is not None:
                read.strict = True
    if read is None:
        # It prints no file's contents: only its repository is judged, by its config (git_read.config_runs).
        chdirs, git_dir_, work_tree_, at = git_read.split_global([_unshield(w) for w in git])
        if at >= len(git):
            return None
        from scout.kb import git_allow

        sub = raw_read.fold(_unshield(git[at]))
        rest = [_unshield(w) for w in git[at + 1 :]]
        engine = _engine_kind(sub, git[at + 1 :])
        engine = engine if engine == git_allow.WORKTREE else ""
        commit = sub == "commit" and _vault_commit(git[at + 1 :])  # allowed in the vault's repository
        read = git_read.GitRead(
            sub=sub, chdirs=chdirs, git_dir=git_dir_, work_tree=work_tree_, reads=False,
            vault_only=(sub == "config" and git_allow.config_write(rest)) or (commit and not engine),
            vault_ok=commit and bool(engine), engine=engine,
            files=git_allow.commit_files(rest) if engine or commit else [], cloned=list(_STATE["engine_clones"]),
        )  # fmt: skip
    elif stripped.fed:  # `… | xargs git cat-file -p`: its objects or paths come from stdin, which the gate can't see
        read.trees, read.pathspecs, read.maybe_paths, read.files, read.no_index = [SUBST], [], [], [], False
    start = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
    given = {}
    for word in words[: len(words) - len(stripped.words)]:
        m = _ASSIGN.match(word)
        if m and m[1] in _GIT_ENV:
            given[m[1]] = _unshield(word.split("=", 1)[1])
    known = _STATE["vars"]

    def chosen(option: str | None, name: str) -> str | None:
        if option is not None:
            return option
        return given.get(name) or (f"${name}" if known.get(name) else None)

    def alternatives(word: str) -> list[str] | None:
        """``word`` as the shell hands it over, once per value (``$PWD`` is the shell's folder, ``start``)."""
        expanded = raw_read.brace_expand(word)
        if expanded is None:
            return None
        return [_put_pwd(one, start, oldpwd) for alt in expanded for one in _substitute(_tilde_dirs(alt))]

    def placed(word: str, where: str) -> list[str]:
        """A folder word as the gate resolves it, from the session's folder: one built from ``$PWD`` already is;
        any other relative one is from ``where``, the folder git is in by then (-C applies first)."""
        out = []
        for one in _substitute(word):
            pwd = bool(re.match(r"^\$(?:PWD\b|\{PWD[}:%#/])", one))
            for value in alternatives(one) or [SUBST]:
                if re.search(r"[*?\[]", value):
                    value = SUBST  # a glob the shell expands: a folder the gate can't know
                out.append(value if pwd or value.startswith(("/", "~", "$")) else _into(where, value).rstrip("/"))
        return out

    wheres = [start]
    for folder in read.chdirs:
        if not folder:
            continue  # `-C ""` leaves git where it is
        wheres = [_into("", one) if one else where for where in wheres for one in placed(folder, where)]
        if len(wheres) > MAX_CHECKED_PATHS:
            return TOO_MANY
    git_dir, work_tree = chosen(read.git_dir, "GIT_DIR"), chosen(read.work_tree, "GIT_WORK_TREE")
    for where in wheres:
        for word in read.files:
            found = _judge_read(word, where, "file", oldpwd)
            if found is not None:
                return found
        if read.no_index:  # files on disk, as `diff -r` and `grep -r` read them
            roots = [*read.maybe_paths, *read.pathspecs] or (["."] if read.unbounded == "cwd" else [])
            for word in roots:
                found = _judge_read(word, where, "covers", oldpwd)
                if found is not None:
                    return found
            continue
        lists = []
        for words_ in (read.trees, read.pathspecs, read.maybe_paths):
            flat: list[str] = []
            for word in words_:
                flat += alternatives(word) or [SUBST]
            lists.append(flat)
        if sum(len(x) for x in lists) > MAX_CHECKED_PATHS:
            return TOO_MANY
        git_dirs: list[str | None] = [None] if git_dir is None else list(placed(git_dir, where))
        work_trees: list[str | None] = [None] if work_tree is None else list(placed(work_tree, where))
        for gd in git_dirs:
            for wt in work_trees:
                one = git_read.GitRead(
                    sub=read.sub, git_dir=gd, work_tree=wt, trees=lists[0], pathspecs=lists[1],
                    maybe_paths=lists[2], unbounded=read.unbounded, fs_changed=_STATE["fs_changed"],
                    links=list(_STATE["links"]), reads=read.reads, vault_only=read.vault_only,
                    engine=read.engine, cloned=read.cloned, vault_ok=read.vault_ok, objects=read.objects,
                    strict=read.strict,
                )  # fmt: skip
                found = _GIT_READ(one, where)
                if found is not None:
                    return found
    return None


# Options whose value is a shell command git runs (`git rebase -x 'cmd'`), as (long names, short letters): read by
# scout.kb.git_read.option_values, so every entry takes abbreviations (`--exe`) and clusters (`-qx`). The
# transports run theirs to reach the other side (`git ls-remote --upload-pack='cmd' .`).
_GIT_RUN_OPTIONS: dict[str, tuple[set[str], set[str]]] = {
    "rebase": ({"exec"}, {"x"}),
    "difftool": ({"extcmd"}, {"x"}),
    "mergetool": ({"tool-cmd"}, set()),
    "filter-branch": (
        {"setup", "tree-filter", "index-filter", "msg-filter", "env-filter", "commit-filter", "parent-filter",
         "tag-name-filter"},
        set(),
    ),
    "ls-remote": ({"upload-pack"}, {"u"}),
    "clone": ({"upload-pack"}, {"u"}),
    "fetch": ({"upload-pack"}, set()),
    "pull": ({"upload-pack"}, set()),
    "fetch-pack": ({"upload-pack", "exec"}, set()),
    "push": ({"receive-pack", "exec"}, set()),
    "send-pack": ({"receive-pack", "exec"}, set()),
    "archive": ({"exec"}, set()),
    "grep": ({"open-files-in-pager"}, {"O"}),
}  # fmt: skip
# Each subcommand's other short options that take a value: in a cluster, the first one takes the rest of the word
# (`-Xours`, `-Xx -x 'cmd'`), so the scan stops there.
_GIT_VALUE_SHORTS: dict[str, set[str]] = {
    "rebase": {"X", "s", "S", "C"},
    "difftool": {"t"},
    "mergetool": {"t"},
    "ls-remote": {"o"},
    "clone": {"b", "c", "o", "j"},
    "fetch": {"o", "j"},
    "pull": {"o", "j", "s", "X", "S"},
    "push": {"o"},
    "archive": {"o"},
}
_GIT_RUN_ENV = (
    "GIT_PAGER", "PAGER", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "EDITOR", "VISUAL", "GIT_SSH_COMMAND",
    "GIT_PROXY_COMMAND", "GIT_EXTERNAL_DIFF",
)  # fmt: skip
# Variables that name a program git runs as is (no shell to judge), or let a URL run one: a run never needs them.
_GIT_PROGRAM_ENV = ("GIT_SSH", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_ALLOW_PROTOCOL")
# Programs and git subcommands that move, link or copy folders: a git read after one is of folders the gate can't
# see yet (scout.kb.git_read.GitRead.fs_changed).
_FOLDER_CHANGERS = {"ln", "mv", "cp", "rsync", "ditto", "install"}
_GIT_FOLDER_CHANGERS = {"worktree", "clone", "mv", "checkout-index", "submodule", "init"}


def _git_programs(words: list[str], cwd: str) -> list[str]:
    """The shell commands a git call runs for you, each from the folder git runs in: ``rebase -x|--exec``,
    ``bisect run``, ``difftool -x|--extcmd``, ``submodule foreach``, ``filter-branch --*-filter``, the transports'
    ``--upload-pack``/``--receive-pack``, and a ``GIT_PAGER``/``PAGER``/``GIT_EDITOR``/… the command sets (a prefix,
    or earlier in it). The gate judges each as the same command run directly (review of #817)."""
    from scout.kb import git_read, raw_read

    stripped = raw_read._strip(words)
    git = _git_words(stripped.words) if stripped.words else None
    if git is None:
        return []
    chdirs, _git_dir, _work_tree, at = git_read.split_global(git)
    sub, args = (raw_read.fold(git[at]), git[at + 1 :]) if at < len(git) else ("", [])
    longs, shorts = _GIT_RUN_OPTIONS.get(sub, (set(), set()))
    programs = git_read.option_values(args, longs, shorts, _GIT_VALUE_SHORTS.get(sub, set()))
    if sub == "bisect" and args[:1] == ["run"] and len(args) > 1:
        programs.append(shlex.join(args[1:]))
    if sub == "submodule":
        rest = [a for a in args if a not in ("-q", "--quiet", "--recursive")]
        if rest[:1] == ["foreach"] and len(rest) > 1:
            programs.append(" ".join(rest[1:]))  # git hands them to a shell as one line
    for word in words[: len(words) - len(stripped.words)]:
        m = _ASSIGN.match(word)
        if m and m[1] in _GIT_RUN_ENV:
            programs.append(word.split("=", 1)[1])
    for name in _GIT_RUN_ENV:
        programs += [v for v in _STATE["vars"].get(name) or [] if v != SUBST]
    where = cwd
    for folder in chdirs:
        if folder:
            where = _into(where, folder)
    return [f"cd {shlex.quote(where)} && {p}" if where else p for p in programs]


# git's own subcommands (git 2.52's builtins and scripts) and the common external one (lfs). Any other in a run is an
# alias or a typo that help.autocorrect may run as a subcommand the gate didn't judge (review of #817, round 5).
_GIT_KNOWN_SUBCOMMANDS = frozenset(
    """
    add am annotate apply archive backfill bisect blame branch bugreport bundle cat-file check-attr check-ignore
    check-mailmap check-ref-format checkout checkout-index cherry cherry-pick citool clean clone column commit
    commit-graph commit-tree config count-objects credential credential-cache credential-store describe diagnose
    diff diff-files diff-index diff-tree difftool fast-export fast-import fetch fetch-pack filter-branch
    fmt-merge-msg for-each-ref for-each-repo format-patch fsck fsck-objects gc get-tar-commit-id grep gui
    hash-object help hook index-pack init init-db interpret-trailers log ls-files ls-remote ls-tree mailinfo
    mailsplit maintenance merge merge-base merge-file merge-index merge-one-file merge-tree mergetool mktag mktree
    multi-pack-index mv name-rev notes pack-objects pack-redundant pack-refs patch-id prune prune-packed pull push
    range-diff read-tree rebase receive-pack reflog refs remote repack replace replay request-pull rerere reset
    restore rev-list rev-parse revert rm send-pack shortlog show show-branch show-index show-ref sparse-checkout
    stage stash status stripspace submodule switch symbolic-ref tag unpack-file unpack-objects update-index
    update-ref update-server-info upload-archive upload-pack var verify-commit verify-pack verify-tag version
    whatchanged worktree write-tree lfs
""".split()
)
# Subcommands that run commands from options and config too many to judge: denied in a run outright.
_GIT_DENIED_SUBCOMMANDS = frozenset({"send-email", "instaweb", "imap-send", "daemon"})


def _git_run_form(words: list[str]) -> str | None:
    """The form of a git call that runs a program the gate can't read, else None: hooks from a template folder
    (``clone``/``init --template``), an ``ext::`` URL (it runs a command), or a ``GIT_SSH``/``GIT_ASKPASS``/
    ``SSH_ASKPASS``/``GIT_ALLOW_PROTOCOL`` the command sets (a prefix, or earlier in it)."""
    from scout.kb import git_read, raw_read

    stripped = raw_read._strip(words)
    git = _git_words(stripped.words) if stripped.words else None
    if git is None:
        return None
    at = git_read.split_global(git)[3]
    sub, args = (raw_read.fold(git[at]), git[at + 1 :]) if at < len(git) else ("", [])
    if not sub:
        return None
    if sub in _GIT_DENIED_SUBCOMMANDS:
        return f"git {sub}"  # runs commands from options and config too many to judge
    plain_git = raw_read.fold(raw_read._command_name(stripped.words[0])) == "git"  # not a git-* script
    if plain_git and sub not in _GIT_KNOWN_SUBCOMMANDS and not _dynamic(sub):
        return "git <unknown subcommand>"  # an alias, or a typo help.autocorrect may run as another
    if sub in ("clone", "init") and git_read.option_values(args, {"template"}, set()):
        return f"git {sub} --template"
    if any(raw_read.fold(a).lstrip("'\"").startswith("ext::") or "=ext::" in raw_read.fold(a) for a in git):
        return "git ext:: URL"
    for word in words[: len(words) - len(stripped.words)]:
        m = _ASSIGN.match(word)
        if m and m[1] in _GIT_PROGRAM_ENV:
            return m[1]
    for name in _GIT_PROGRAM_ENV:
        if _STATE["vars"].get(name):
            return name
    return None


# A run's git calls are judged by scout.kb.git_allow's lists: any other form is refused under this name.
GIT_FORM = "git form not allowed in a run"
# A command that sets what decides which git runs or how: a GIT_* variable (GIT_EXEC_PATH, GIT_SSH_COMMAND,
# GIT_EDITOR, GIT_OBJECT_DIRECTORY…), an editor or pager (EDITOR, VISUAL, PAGER, LESSOPEN), PATH or zsh's `path`,
# the command table zsh keeps (`commands`, `aliases`, `functions`, `hash`, `alias`), or a function named git. Read
# from the whole command's text, set by any means (`read -r GIT_SSH_COMMAND`, `print -v`, an export): a git call in
# it is refused (review of #817, round 6).
_GIT_ENV_TEXT = re.compile(
    r"(?<![A-Za-z0-9_])(?:GIT_[A-Za-z0-9_]+|EDITOR|VISUAL|PAGER|MANPAGER|LESSOPEN|LESSCLOSE)(?![A-Za-z0-9_])"
    # `exec -a NAME git …`: git takes its subcommand from the name it runs under (round 9; zsh's ARGV0: _argv0_set)
    r"|(?<![\w/.-])exec\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*a"
    r"|(?<![\w/.-])(?:commands|aliases|galiases|saliases|functions|alias|unalias|unhash|enable|disable)"
    r"(?![\w/.-])"
    r"|(?<![\w/.-])hash(?![\w/.-])(?!\s*(?:-r\b|$|[;&|\n)]))"  # `hash -r` only forgets: fine
    r"|(?<![\w/.-])git\s*\(\s*\)|\bfunction\s+\S*git"
)


# PATH, or zsh's `path` tied to it: a change is judged by where `git` then resolves (_path_keeps_git).
_PATH_WORD = re.compile(r"(?<![A-Za-z0-9_])PATH(?![A-Za-z0-9_])|(?<![\w/.-])path(?![\w/.-])")
_SYSTEM_GITS = (
    "/usr/bin/git",
    "/opt/homebrew/bin/git",
    "/usr/local/bin/git",
    "/Applications/Xcode.app/Contents/Developer/usr/bin/git",
    "/Library/Developer/CommandLineTools/usr/bin/git",
)


# Builtins that set the variables they name (a PATH they name is a change the gate can't follow).
_PATH_SETTER = re.compile(
    r"(?:^|\s)(?:export|declare|typeset|local|readonly|integer|float|read|vared|getopts|zparseopts|unset|print|printf"
    r"|set|mapfile|readarray|select|for|zstyle|zformat|strftime|getln|sysread|let)(?:\s|$)"
)


def _system_git(path: str) -> bool:
    real = os.path.realpath(path)
    return (
        os.path.normpath(path) in _SYSTEM_GITS
        or real in _SYSTEM_GITS
        or real.startswith(("/opt/homebrew/Cellar/git/", "/usr/local/Cellar/git/"))
    )


# A quoted word that starts with a name the git checks watch stays visible to them (`export "GIT_DIR=x"`,
# `read -r "PATH"`); any other quoted text (a commit message, a --grep pattern) is data to them.
_WATCHED_START = re.compile(
    r"\$?[\"']?(?:GIT_|PATH\b|path\b|EDITOR|VISUAL|PAGER|MANPAGER|LESSOPEN|LESSCLOSE|ARGV0|commands\b|aliases\b|galiases\b"
    r"|saliases\b|functions\b|alias\b|unalias\b|hash\b|unhash\b|enable\b|disable\b|git\s*\()"
)


_SOURCE = re.compile(r"(?:^|[\s;&|(){}])(?:builtin\s+|command\s+)?(?:source|\.)\s+(\S+)")


def _sources_text(text: str) -> bool:
    """Whether ``text`` sources anything but a plain file (stdin, a pipe, a substitution, a variable)."""
    for m in _SOURCE.finditer(text):
        arg = m[1].strip("\"'")
        if not re.fullmatch(r"[A-Za-z0-9_./~+-]+", arg) or arg.startswith("/dev/") or arg == "-":
            return True
    return False


def _scanned_texts() -> list[tuple[str, str]]:
    """Each command the walk has read so far (the outer one, and each ``sh -c``, ``eval``, substitution and
    here-document fed to a shell, as its own), without here-document bodies, and the same with quoted text
    blanked but for words that start with a watched name: ``(text, masked)``, at the same positions."""
    if any(_sources_text(text) for text in _STATE["texts"]):
        # `source /dev/stdin <<EOF`, `. <(printf …)`: the shell runs that text, quotes and here-documents too
        # (review of #817, round 7): every text is read as it is.
        return [(text, text) for text in _STATE["texts"]]
    out = []
    for text in _STATE["texts"]:
        text = _split_heredocs(text)[0]
        masked, at = [], 0
        for a, b in _quoted_spans(text):
            masked.append(text[at:a])
            masked.append(text[a:b] if _WATCHED_START.match(text, a) else "\0" * (b - a))
            at = b
        masked.append(text[at:])
        out.append((text, "".join(masked)))
    return out


# Folders a run may put in PATH besides the ones already there: fixed system ones only (/usr/local/bin is the user's
# on an Intel Mac's Homebrew).
_SAFE_PATH_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/opt/homebrew/bin")


# An assignment to PATH or zsh's path, or to fpath/FPATH (where `autoload` finds the files it runs as functions).
_SEARCH_PATH_SET = re.compile(
    r"(?<![\w$./-])(PATH|path|FPATH|fpath)(?:\[[^\]]*\])?\+?=(\([^)]*\)|\"[^\"]*\"|'[^']*'|[^\s;&|()]*)"
)
_OLD_SEARCH_PATH = re.compile(r"\$\{?(?:PATH|path|FPATH|fpath)\}?|\$\{?(?:path|fpath)\[[@*]\]\}?")
# Folders a run writes freely besides the vault: the temp folders.
_TEMP_DIRS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")
# Why a run-writable folder on PATH or fpath is refused (with SCRIPT_FORM, whose message the gate knows).
PATH_FOLDER_WHY = "a folder the run can write, put on fpath: a function file there is one the gate never read"


def _search_path_escape(command: str) -> str | None:
    """A SCRIPT_FORM refusal when the command puts on zsh's fpath (FPATH) a folder a run can write: a relative one,
    one in the folder the command runs in (the vault), or a temp folder (review of #840, round 2: `fpath=(tmp
    $fpath); autoload f; f`). PATH is the bare-word rule's (#879), which judges each program found after a change."""
    masked = _mask_quoted(command)
    base = (_STATE.get("session_cwd") or "").rstrip("/")
    home = (_STATE.get("home") or "").rstrip("/")
    known = {os.path.normpath(d) for d in (_STATE.get("run_path") or "").split(":") if d.startswith("/")}
    for m in _SEARCH_PATH_SET.finditer(command):
        if masked[m.start()] == "\0":
            continue  # inside quotes: text
        if m[1] in ("PATH", "path"):
            continue  # the bare-word PATH rule's (#879): a program found there is judged where it runs
        value = m[2]
        array = value.startswith("(")
        value = value[1:-1] if array else value.strip("\"'")
        # A `${…}` is one entry, whatever its colons (`${OLD:-}`): split around it.
        value = re.sub(r"\$\{[^}]*\}", "$__scout_param__", value)
        entries = value.split() if array else value.split(":")
        for entry in entries:
            entry = _OLD_SEARCH_PATH.sub("", entry.strip("\"'"))
            for start in ("$PWD", "${PWD}", "~+"):
                if entry.startswith(start) and base:
                    entry = base + entry[len(start) :]
            for start in ("~/", "$HOME/", "${HOME}/"):
                if entry.startswith(start) and home:
                    entry = home + "/" + entry[len(start) :]
            if not entry or _dynamic(entry) or entry.startswith("~") or (home and entry.startswith(home + "/")):
                continue  # one built at run time, or under the home: the PATH checks' (#879), not this rule's
            folder = os.path.normpath(entry if entry.startswith("/") else (base or ".") + "/" + entry)
            if folder in known:
                continue  # already on the run's PATH: reordered, not added
            if base and m[1] in ("PATH", "path") and folder == base + "/.venv/bin":
                continue  # the vault's own environment (`.venv/bin`, `$PWD/.venv/bin`): its programs run by path anyway
            if not entry.startswith("/"):
                return f"{SCRIPT_FORM} ({PATH_FOLDER_WHY})"
            in_vault = bool(base) and (folder == base or folder.startswith(base + "/"))
            if in_vault:
                return f"{SCRIPT_FORM} ({PATH_FOLDER_WHY})"
            if any(folder == t or folder.startswith(t + "/") for t in _TEMP_DIRS):
                return f"{SCRIPT_FORM} ({PATH_FOLDER_WHY})"
    return None


def _holds(folder: str, word: str) -> bool:
    """Whether ``folder`` holds a program the shell would run for ``word``."""
    path = os.path.join(folder, word)
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _run_cant_write(path: str) -> bool:
    """Whether the run surely can't put a file of its own at ``path`` (absolute): neither it nor any folder above
    it, as spelled or with its links followed, is writable by this user. The run's sandbox only takes writes
    away, so what the user can't write the run can't either."""
    for start in {os.path.normpath(path), os.path.realpath(path)}:
        at = start
        while True:
            if os.path.lexists(at) and os.access(at, os.W_OK):
                return False
            parent = os.path.dirname(at)
            if parent == at:
                break
            at = parent
    return True


# A command whose argument is read as arithmetic, even quoted (`[[ 1 -eq 'PATH = 1' ]]`, `shift 'PATH = 0'`).
_ARITH_ARGUMENT = re.compile(
    r"(?:^|\s)(?:let|shift|break|continue|return|exit|repeat|integer|float|ulimit)\s|(?:^|\s)-(?:eq|ne|lt|le|gt|ge)\s"
    r"|(?:^|\s)print\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*C"
)


def _in_arith_bracket(before: str) -> bool:
    """Whether the text after ``before`` sits inside an open ``((``, ``[`` or ``${``: brackets are counted, so
    ``$[ x[1], PATH = 1 ]``'s inner ``]`` doesn't close it (round 4 of #879)."""
    stack: list[str] = []
    i = 0
    while i < len(before):
        two, c = before[i : i + 2], before[i]
        if two in ("((", "${"):
            stack.append(two)
            i += 2
            continue
        if two == "))" and stack and stack[-1] == "((":
            stack.pop()
            i += 2
            continue
        if c in "[{(":
            stack.append(c)
        elif c == "]" and "[" in stack:
            while stack.pop() != "[":
                pass
        elif c == "}" and stack and stack[-1] in ("{", "${"):
            stack.pop()
        elif c == ")" and stack and stack[-1] == "(":
            stack.pop()
        i += 1
    return any(k in ("((", "${", "[") for k in stack)


def _path_keeps_git(
    command: str, masked: str | None = None, word: str | None = None, lone: bool = True, body: bool = False
) -> bool:
    """Whether every change the command makes to PATH (or zsh's ``path``) only reorders the folders the run's PATH
    already has or adds fixed system folders (:data:`_SAFE_PATH_DIRS`): never a folder of its own, which could hold
    a planted ``git``, ``ssh`` or a hook's ``python3`` (review of #817, round 7). Assignments in every spelling count
    (``PATH=``, ``PATH+=``, ``path=(…)``, ``path[1,0]=``, ``${PATH::=…}``, ``${PATH:=…}``, ``${PATH=…}``); PATH set any
    other way (``read``, ``typeset``, ``export PATH`` alone, ``${(P)…}``) is refused. An empty entry is the folder
    the command runs in: refused too.

    With ``word`` (a command word without a slash, see :func:`_path_word_form`) the question is where the changed
    PATH finds that program: each change's folders are read in order, and it is fine once a folder the run had or
    can't write (:func:`_run_cant_write`) holds the word, or the old PATH does where the change keeps it
    (``$PATH``; only when the command changes PATH once, ``lone``, since after another change ``$PATH`` is no
    longer the run's). A folder of the run's own, or one the gate can't work out, before that is refused.

    ``body``: ``command`` is an expanding here-document's body, where only expansions run, so a spaced ``PATH =``
    counts only inside one (``$(( … ))``, ``$[ … ]``, ``${ … }``)."""
    home = (_STATE["home"] or "").rstrip("/")
    run_dirs = [os.path.normpath(d) for d in (_STATE.get("run_path") or "").split(":") if d.startswith("/")]
    allowed = set(run_dirs) | set(_SAFE_PATH_DIRS)
    text = command if masked is None else masked
    if "${(P)" in command or "${(P" in command:
        return False

    def fine(entries: list[str], old: tuple[str, ...]) -> bool:
        for raw in entries:
            raw = raw.strip("\"'")
            if raw in old:  # the old value
                if word is not None and lone and any(_holds(d, word) for d in run_dirs):
                    return True  # the old PATH has it, before anything the change puts after
                continue
            if not raw:
                return False  # an empty entry: the folder the command runs in
            folder = raw
            for start_ in ("~/", "$HOME/", "${HOME}/"):
                if folder.startswith(start_) and home:
                    folder = home + "/" + folder[len(start_) :]
            if _dynamic(folder) or not folder.startswith("/"):
                return False
            folder = os.path.normpath(folder)
            if folder not in allowed and (word is None or not _run_cant_write(folder)):
                return False
            if word is not None and _holds(folder, word):
                return True
        return True

    for m in _PATH_WORD.finditer(text):
        name, start = m[0], m.start()
        if command[max(0, start - 2) : start] == "${":
            param = re.match(r"(?::?:?=|=)([^}]*)\}", command[m.end() :])
            if param is not None:  # `${PATH::=…}`: an assignment
                if not fine(param[1].split(":" if name == "PATH" else None), ("$PATH", "${PATH}", "$path")):
                    return False
            continue  # else a read of it
        if command[max(0, start - 1) : start] == "$":
            continue  # a read of it
        rest = command[m.end() :]
        index = re.match(r"\[[^\]]*\]", rest)
        if index is not None:
            rest = rest[index.end() :]
        op = re.match(r"\+?=", rest)
        if op is None:
            # Not an assignment: it counts only as a setter's argument (`export PATH`, `read -r PATH`, `typeset
            # path`, `for path in …`); anywhere else it is a word of data (`grep path`, `git log -- path`).
            segment = re.split(r"[;&|\n(){}`]", text[:start])[-1]
            if _PATH_SETTER.search(segment) or index is not None:
                return False
            # Arithmetic assigns with spaces and with an operator (`(( PATH = 1 ))`, `$[a, PATH *= 2]`, `let
            # "PATH = 1"`), and so do a substring's offset (`${x: PATH = 1}`), zsh's padding flags (`${(l: PATH = 1
            # :)x}`) and the builtins that take a number (`repeat`, `break`, `shift`, zsh's `printf %d`): a value the
            # gate doesn't work out. A spaced `PATH =` is data only as a plain `echo`'s argument outside any
            # expansion (review of #879, round 3); everywhere else it is refused.
            arith = re.match(r"\s*(\*\*|<<|>>|[-+*/%&|^])?=(?!=)", rest)
            if arith is not None:
                # Inside an expansion it assigns, quoted or not; elsewhere only outside quotes (`git commit -m
                # "PATH = x"` is data). Brackets are counted, so a nested `x[1]` doesn't close `$[ … ]` (round 4).
                if _in_arith_bracket(text[:start]):
                    return False
                if body:
                    continue
                if any(a < start < b for a, b in _quoted_spans(command)):
                    # Quoted, it is data but as an argument read as arithmetic (`[[ 1 -eq 'PATH = 1' ]]`, `shift
                    # 'PATH = 0'`, `printf %d 'PATH = 1'`): `git commit -m "PATH = x"` is a message (round 4).
                    raw_segment = re.split(r"[;&|\n(){}`]", command[:start])[-1]
                    if _ARITH_ARGUMENT.search(segment) or _PRINTF_NUMERIC.search(raw_segment):
                        return False
                    continue
                if arith[1] or segment.split()[:1] != ["echo"]:
                    return False
            continue
        rest = rest[len(op[0]) :]
        appends = op[0] == "+=" and index is None  # `PATH+=:x`, `path+=(x)`: after the old value
        if name == "path":
            group = re.match(r"\(([^()]*)\)", rest)
            values = group[1].split() if group else [re.match(r"[^\s;&|()]*", rest)[0]]  # type: ignore[index]
            if not fine([*(["$path"] if appends else []), *values], ("$path", "${path}", "$path[@]", "${path[@]}")):
                return False
        else:
            value = re.match(r'"([^"]*)"|\'([^\']*)\'|([^\s;&|()]*)', rest)
            raw = (
                (value[1] if value[1] is not None else value[2] if value[2] is not None else value[3]) if value else ""
            )
            if not fine((("$PATH" if appends else "") + raw).split(":"), ("$PATH", "${PATH}")):
                return False
    return True


# A command word without a slash that the PATH the command changed (or the table `hash` fills) may find in a folder
# the run can write, or in one the gate can't work out: a file the run wrote, run by a name the gate never reads
# (PR #840's security review, 2026-11-30). Refused until the gate reads script files.
PATH_FORM = "a program found through a PATH the run changed"
# The key in ``_STATE["hashed"]`` for a change to the whole command table (`commands=(…)`, `set -A commands`): every
# bare word may then be any file.
_ANY_WORD = "\0"
# zsh's `commands[(e)ls]=…`: an assignment through a subscript flag, which the parser's words lose (round 3 of #879).
_FLAGGED_TABLE_KEY = re.compile(r"(?<![\w$])commands\[\s*\([^\]]*\]\+?=")
# Words the shell never looks up in PATH: its reserved words and zsh's builtins (bash's are among them).
_NOT_LOOKED_UP = frozenset(
    """
    ! [[ ]] (( { } if then elif else fi for foreach end while until do done case esac select repeat function time
    coproc nocorrect noglob in always
    . : [ alias autoload bg bindkey break builtin bye cd chdir command compdef continue declare dirs disable disown
    echo emulate enable eval exec exit export false fc fg float functions getln getopts hash history integer jobs
    kill let limit local log logout popd print printf pushd pushln pwd r read readonly rehash return sched set
    setopt shift source suspend test times trap true ttyctl type typeset ulimit umask unalias unfunction unhash
    unlimit unset unsetopt vared wait whence where which zcompile zformat zle zmodload zparseopts zregexparse
    zstyle
    """.split()
)
# `disable echo`, `unfunction f`, `enable -n`: then a builtin's or a function's name is looked up like any program.
_TURNS_NAMES_OFF = re.compile(r"(?<![\w/.-])(?:disable|enable|unfunction|unhash|unalias|unset)(?![\w/.-])")
# Each place a command sets PATH or `path`: `PATH=`, `PATH+=`, `path[1,0]=`, `${PATH::=`.
_PATH_SET = re.compile(r"(?<![A-Za-z0-9_$])(?:PATH|path)(?:\[[^\]]*\])?\+?=|\$\{PATH:{0,2}=")
# An assignment to it that double quotes don't stop: arithmetic (`$[PATH=5]`, `$a[PATH=5]`, `$((PATH=5))`, a
# substring's offset `${x: PATH = 1}`) and `${PATH::=…}`.
_QUOTED_PATH_SET = re.compile(r"[\[(,:]\s*(?:PATH|path)\s*(?:\*\*|<<|>>|[-+*/%&|^])?=(?!=)|\$\{(?:PATH|path):{0,2}=")


# A printf (or zsh's `print -f`) numeric format: zsh reads its arguments as arithmetic. The format is often quoted.
_PRINTF_NUMERIC = re.compile(r"(?:printf|print\s(?:[^;&|\n]*\s)?-[A-Za-z]*f)[^;&|\n]*%[-+ #0-9.*]*[diouxXeEfgGaAc]")
# Where the shell reads a variable's value as arithmetic, so a value such as `PATH=1` assigns it: `((`, `$((`, `$[`,
# `let`, an array subscript, a substring's offset (`${x:n}`, not `${x:-…}`), zsh's padding flags, `[[ … -eq … ]]`,
# an integer or float variable, the builtins that take a number, and zsh's `(e)` flag (it runs a value's
# expansions). A printf numeric format is matched apart (:data:`_PRINTF_NUMERIC`).
_ARITH_CONTEXT = re.compile(
    r"\(\(|\$\[|\$\{!|[A-Za-z0-9_@*}]\[|\$\{[^}]*?:(?![-+=?:])|\$\{\([^)]*[lre]|(?:^|\s)-(?:eq|ne|lt|le|gt|ge)(?![\w-])"
    r"|(?:^|[\s;&|(){}`])(?:let|integer|float)(?:\s|$)"
    r"|(?:^|[\s;&|(){}`])(?:repeat|break|continue|shift|return|exit)\s+(?![0-9]+(?:[\s;&|)]|$))[^\s;&|)]"
    r"|(?:^|[\s;&|(){}`])(?:typeset|declare|local|export|readonly)\s+(?:[-+][A-Za-z0-9]*\s+)*[-+][A-Za-z0-9]*[iEF]"
    r"|(?:^|[\s;&|(){}`])print\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*C"  # zsh's `print -C x`: a number of columns
)
# Arithmetic an expanding here-document's body runs: only its expansions (`$((x))`, `$[x]`, `${a[x]}`, `${s:x}`).
_BODY_ARITH = re.compile(r"\$\(\(|\$\[|\$\{[^}]*?:(?![-+=?:])|\$\{\([^)]*[lre]|\$\{?[A-Za-z_][A-Za-z0-9_]*\[")
# The pieces a value could give to spell `PATH` or `path` next to another value's piece.
_NAME_PREFIXES = frozenset(n[:k] for n in ("PATH", "path") for k in range(1, 5))
_NAME_SUFFIXES = frozenset(n[k:] for n in ("PATH", "path") for k in range(4))
_IDENTIFIER = re.compile(r"(?<![\w])[A-Za-z_][A-Za-z0-9_]*")
_INTEGER_DECLARED = re.compile(
    r"(?:^|[\s;&|(){}`])(?:typeset|declare|local|export|readonly)\s+(?:[-+][A-Za-z0-9]*\s+)*[-+][A-Za-z0-9]*[iEF]"
    r"|(?:^|[\s;&|(){}`])(?:integer|float)(?:\s|$)"
)
# A word the shell can't split, glob or read as an option: a file operand, or the value a bare `$NAME` one holds.
_FILE_WORD = r"[A-Za-z0-9_./~@%+,:=][A-Za-z0-9_./~@%+,:=-]*"
_LITERAL_WORD = re.compile(_FILE_WORD)
_GREP_PATTERN = r"(?:'[^']*'|\"[^\"$`\\]*\"|[A-Za-z0-9_./~@%+,:=^][A-Za-z0-9_./~@%+,:=^-]*)"
_GREP_INPUT = rf"(?:\s+{_FILE_WORD}|\s*<\s*{_FILE_WORD})?"
# The last stage of a command substitution whose output is a number, so a value set from it is no code (round 5 of
# #879): `wc` on its input (with a file argument it prints the name too), `date` with numeric conversions only
# (`%Z`, `%A` print words), `seq`, `git rev-list --count`, `grep -c` on its input or one literal file, `nproc`,
# `id -u`. A commit id is no number: `abc1234` names a variable.
_NUMBER_OUTPUT = re.compile(
    rf"\s*(?:wc(?:\s+-[lwcmL]+)*(?:\s*<\s*{_FILE_WORD})?"
    r"|date(?:\s+-u)?\s+(['\"]?)\+(?:%[sYmdHMSjuwyeGVUWCgklz]|[-:/. 0-9])+\1"
    r"|seq(?:\s+-?[0-9.]+)+"
    r"|git\s+rev-list\s+--count(?:\s+(?!-)[\w./~^@{}-]+)*"
    rf"|grep(?=(?:\s+-[civwxEFGhs]+)*?\s+-[A-Za-z]*c)(?:\s+-[civwxEFGhs]+)*(?:\s+--)?\s+{_GREP_PATTERN}{_GREP_INPUT}"
    r"|nproc|id\s+-[ug])\s*"
)
# A pipeline that prints line numbers (#879 replay): `grep -n PAT FILE | cut -d: -f1` or `| awk -F: '{print $1}'`,
# with `head`/`tail -n K` before or after, `sort -n` or `uniq` after. grep's options are only those that keep each
# line `N:…` (round 5: no `-A`/`-B`/`-C`/`-NUM` context, `-H`, `-r`, `-Z`, `-z`, `-l`, `-c`, `--color`, `-P`); it
# reads its input or ONE literal file, so no file name leads a line. A `$NAME` or `"$NAME"` file (group `file`)
# counts only when the command sets NAME once, to a literal word, and never sets IFS (:func:`_arith_through_value`).
_HEAD_TAIL = r"(?:head|tail)(?:\s+(?:-n\s*\+?[0-9]+|-[0-9]+))?"
_LINE_NUMBER_OUTPUT = re.compile(
    r"\s*grep((?:\s+(?:-[nivwxEFGhsob]+|-m\s*[0-9]+|--color=never))*)"
    rf"(?:\s+-e\s*{_GREP_PATTERN}|(?:\s+--)?\s+{_GREP_PATTERN})"
    rf"(?:\s+(?:{_FILE_WORD}|(?P<quote>\"?)\$\{{?(?P<file>[A-Za-z_][A-Za-z0-9_]*)\}}?(?P=quote))|\s*<\s*{_FILE_WORD})?"
    rf"(?:\s*\|\s*{_HEAD_TAIL})*"
    r"\s*\|\s*(?:cut\s+(?:-d\s*(?::|':'|\":\")\s+-f\s*1|-f\s*1\s+-d\s*(?::|':'|\":\"))"
    r"|awk\s+-F\s*(?::|':'|\":\")\s+'\{\s*print\s+\$1;?\s*\}')"
    rf"(?:\s*\|\s*(?:{_HEAD_TAIL}|sort(?:\s+-[nru]+)*|uniq))*\s*"
)
# Variables the shell sets from input or the last command, never from an assignment the gate reads: `read` and
# `select` with no name, `getopts`, zsh's `=~` and `mapfile`, `$_`, and zsh's `argv` (the positional parameters).
_INPUT_NAMES = frozenset(("REPLY", "reply", "OPTARG", "MAPFILE", "BASH_REMATCH", "MATCH", "match", "argv", "_"))
# In text arithmetic reads, what the gate can't read (round 5 of #879): a positional or special parameter whose
# value comes from outside (`$1`, `${@}`, `$*`, `$_`, `$-`, `$0`), and a name built as the command runs: a word
# glued to an expansion (`x$v`, `${v}x`, `$v$w`).
_ARITH_UNREADABLE = re.compile(r"\$(?:[0-9*@_-]|\{[0-9*@_-])|(?<=[A-Za-z0-9_}])\$|\$\{[^{}]*\}(?=[A-Za-z0-9_])|`")
_ASSIGN_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")
# The builtins that set a variable from input or a format, not from an assignment's text (round 4 of #879).
_VALUE_READERS = frozenset(
    ("read", "vared", "mapfile", "readarray", "getln", "sysread", "zparseopts", "printf", "print")
)
_COMMAND_START = frozenset((";", "&", "|", "(", ")", "\n", "{", "}", "!", "do", "then", "else", "elif", "if", "while"))
_COMMAND_START_WORDS = _COMMAND_START | {"until", "time", "nohup", "builtin", "command", "noglob"}


def _closing(text: str, i: int) -> int:
    """The index after the bracket that closes the one at ``text[i]`` (``(``, ``[`` or ``{``), or the end."""
    opener = text[i]
    closer = {"(": ")", "[": "]", "{": "}"}[opener]
    depth, k = 0, i
    while k < len(text):
        c = text[k]
        if c == "\\":
            k += 2
            continue
        if c == "'" and opener != "[":
            end = text.find("'", k + 1)
            k = (len(text) if end < 0 else end) + 1
            continue
        if c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return k + 1
        k += 1
    return len(text)


def _shell_words(text: str) -> list[tuple[int, str]]:
    """``text`` split into the shell's words, each with its start, quotes and expansions kept as written; an
    operator (``;``, ``&``, ``|``, ``(``, ``)``, ``<``, ``>``, a newline) is a word of its own, and a comment is
    dropped. An array assignment (``a=(x "y")``) is one word."""
    words: list[tuple[int, str]] = []
    i, n, start = 0, len(text), -1

    def end_word(at: int) -> None:
        nonlocal start
        if start >= 0:
            words.append((start, text[start:at]))
            start = -1

    while i < n:
        c = text[i]
        if c in " \t":
            end_word(i)
            i += 1
            continue
        if c in ";&|()<>\n":
            if c == "(" and start >= 0 and _ASSIGN_WORD.fullmatch(text[start:i]):
                i = _closing(text, i)  # `a=(…)`
                continue
            end_word(i)
            words.append((i, c))
            i += 1
            continue
        if c == "#" and start < 0:
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        if start < 0:
            start = i
        if c == "\\":
            i += 2
        elif c == "'":
            end = text.find("'", i + 1)
            i = (n if end < 0 else end) + 1
        elif c == '"' or (c == "$" and text[i + 1 : i + 2] == "'"):
            j = i + (2 if c == "$" else 1)
            quote = text[j - 1]
            while j < n and text[j] != quote:
                if text[j] == "\\":
                    j += 1
                elif quote == '"' and text[j] == "$" and text[j + 1 : j + 2] in ("(", "{"):
                    j = _closing(text, j + 1) - 1
                j += 1
            i = j + 1
        elif c == "$" and text[i + 1 : i + 2] in ("(", "{", "["):
            i = _closing(text, i + 1)
        elif c == "`":
            end = text.find("`", i + 1)
            i = (n if end < 0 else end) + 1
        else:
            i += 1
    end_word(n)
    return words


# The programs a "number" substitution runs (:data:`_NUMBER_OUTPUT`, :data:`_LINE_NUMBER_OUTPUT`).
_PRODUCERS = frozenset(
    ("grep", "cut", "awk", "head", "tail", "sort", "uniq", "wc", "date", "seq", "nproc", "id", "git")
)
# What makes every program word mean something the gate can't read (round 6 of #879): an alias, a sourced or
# autoloaded file, a builtin loaded or remapped, a hash entry, a function set through zsh's `functions[…]`, code
# built for `eval`.
_RENAMES_PROGRAMS = re.compile(
    r"(?:^|[\s;&|(){}`])(?:alias|unalias|source|enable|builtin|hash|autoload|zmodload|eval)(?=[\s;&|)]|$)"
    r"|(?:^|[;&|(){}\n`])\s*\.\s|\bfunctions\["
)


def _redefined_producers(texts: list[str]) -> frozenset[str]:
    """The producers (:data:`_PRODUCERS`) the command defines as functions or aliases, in any text the walk read:
    all of them once it sources a file or aliases, loads or remaps any name (:data:`_RENAMES_PROGRAMS`), since a
    ``cut() { printf 'PATH=1'; }`` prints what it likes."""
    found = [_text_producers(text) for text in texts]
    if _STATE.get("sourced") or any(renames for renames, _names in found):
        return _PRODUCERS
    named = set(_STATE.get("functions", {})) | set(_STATE.get("aliased", set()))
    for _renames, names in found:
        named |= names
    return frozenset(named & _PRODUCERS)


# The walk asks these of every text it has read, at each segment: once per text (a script's text is walked segment
# by segment, so asking again made a 16 KiB script take seconds: review of #840, round 3).
@functools.lru_cache(maxsize=4096)
def _text_producers(text: str) -> tuple[bool, frozenset[str]]:
    """Whether ``text`` renames programs (:data:`_RENAMES_PROGRAMS`), and the producers it defines."""
    if _RENAMES_PROGRAMS.search(text):
        return True, frozenset()
    pattern = r"(?:^|[\s;&|(){{}}`])(?:function\s+(?:[\w.-]+\s+)*{name}\b|{name}\s*\(\s*\))"
    return False, frozenset(name for name in _PRODUCERS if re.search(pattern.format(name=name), text))


@functools.lru_cache(maxsize=8192)
def _text_has(pattern: re.Pattern[str], text: str) -> bool:
    return pattern.search(text) is not None


def _number_body(body: str) -> bool:
    """Whether the command substitution ``body`` prints only a number (:data:`_NUMBER_OUTPUT`, on its last stage)
    or line numbers (:func:`_line_numbers`): one pipeline, since ``echo PATH=1; wc -l < f`` and ``|| wc -l`` print
    another command's output too."""
    if re.search(r"[;&\n`]|\|\||\$\(", body):
        return False
    words = {(stage.split() or [""])[0] for stage in body.split("|")}
    if words & _STATE.get("redefined", frozenset()):
        return False  # `cut() { printf 'PATH=1'; }`: the command's own `cut` prints what it likes
    return bool(_NUMBER_OUTPUT.fullmatch(body.split("|")[-1]) or _line_numbers(body))


def _arith_unreadable(reads: str) -> bool:
    """Whether text arithmetic reads (:func:`_arith_reads`) holds a value the gate can't read (round 5 of #879): a
    command's output but for a number (``(( $(cat f) ))``, `` `…` ``, ``$(<f)``), a positional or special parameter
    or a name built as the command runs (:data:`_ARITH_UNREADABLE`)."""
    if _ARITH_UNREADABLE.search(reads):
        return True
    i = 0
    while (k := reads.find("$(", i)) >= 0:
        if reads[k + 2 : k + 3] == "(":
            i = k + 3
            continue
        end = _closing(reads, k + 1)
        m = _line_numbers(reads[k + 2 : end - 1])
        if not _number_body(reads[k + 2 : end - 1]) or (m and m["file"]):
            return True
        i = end
    return False


def _line_numbers(body: str) -> re.Match[str] | None:
    """The match when the command substitution ``body`` prints only line numbers (:data:`_LINE_NUMBER_OUTPUT`)."""
    m = _LINE_NUMBER_OUTPUT.fullmatch(body)
    return m if m and any("n" in flag for flag in re.findall(r"-([A-Za-z]+)", m[1])) else None


def _line_number_subs(element: str) -> tuple[str, set[str]]:
    """``element`` with each line-number substitution (:func:`_line_numbers`) put as ``0``, and the variables named
    bare as their file, which must hold a literal word (bash splits ``$F``: two files lead each line with a name)."""
    out, names, i = "", set(), 0
    while (k := element.find("$(", i)) >= 0:
        if element[k + 2 : k + 3] == "(":
            out += element[i : k + 3]
            i = k + 3
            continue
        end = _closing(element, k + 1)
        m = _line_numbers(element[k + 2 : end - 1])
        out += element[i:k] + ("0" if m else element[k:end])
        if m and m["file"]:
            names.add(m["file"])
        i = end
    return out + element[i:], names


def _value_parts(raw: str) -> list[str] | None:
    """The literal pieces of the shell word ``raw`` with its quotes taken off, split where an expansion stands (a
    variable's value, ``$((…))``; a ``${v:-word}``'s word is read as pieces too), or None when the gate can't read
    it: ``$'…'`` (its escapes can spell anything) or a command's output."""
    parts = [""]
    i, quoted = 0, False
    while i < len(raw):
        c = raw[i]
        nxt = raw[i + 1 : i + 2]
        if c == "\\":
            parts[-1] += nxt
            i += 2
        elif c == "'" and not quoted:
            end = raw.find("'", i + 1)
            end = len(raw) if end < 0 else end
            parts[-1] += raw[i + 1 : end]
            i = end + 1
        elif c == '"':
            quoted = not quoted
            i += 1
        elif c == "`" or (c == "$" and nxt == "'" and not quoted):
            return None
        elif c == "$" and nxt in ("(", "[", "{"):
            end = _closing(raw, i + 1)
            if nxt == "(" and raw[i + 2 : i + 3] != "(":
                body = raw[i + 2 : end - 1]
                if not _number_body(body):
                    return None  # a command's output, but for a number
            if nxt == "{":
                inner = raw[i + 2 : end - 1]
                if "`" in inner or re.search(r"\$\((?!\()", inner):
                    return None
                name = re.match(r"(?:\([^)]*\))?[#!^=~+]*(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])(?:\[[^\]]*\])?", inner)
                word = (inner[name.end() :] if name else inner).lstrip(":-=+?#%/^,~")
                sub = _value_parts(word) if word else []
                if sub is None:
                    return None
                parts += sub
            parts.append("")
            i = end
        elif c == "$" and nxt and (nxt.isalnum() or nxt in "_@*#?$!-"):
            name = re.match(r"[A-Za-z_][A-Za-z0-9_]*|.", raw[i + 1 :])
            i += 1 + (name.end() if name else 1)
            parts.append("")
        else:
            parts[-1] += c
            i += 1
    return parts


def _forms_path(parts: list[str]) -> bool:
    """Whether a value's literal ``parts`` could, read as arithmetic, set PATH: they name it, start with the end of
    its name (``TH=1`` after another value's ``PA``), end with its start, or start with an assignment's operator."""
    for part in parts:
        if re.search(r"(?<![A-Za-z0-9_])(?:PATH|path)(?![A-Za-z0-9_])", part):
            return True
        lead = re.match(r"[A-Za-z0-9_]+", part)
        tail = re.search(r"(?:^|[\s,(?:=])([A-Za-z_][A-Za-z0-9_]*)$", part)
        if (lead and lead[0] in _NAME_SUFFIXES) or (tail and tail[1] in _NAME_PREFIXES):
            return True
        if re.match(r"\s*(?:(?:\*\*|<<|>>|[-+*/%&|^])?=(?!=)|\+\+(?!\w)|--(?!\w))", part):
            return True
    return False


def _arith_reads(shell: str) -> str:
    """The parts of the shell text ``shell`` that arithmetic reads: what sits in ``((…))``, ``$[…]`` or a
    subscript, a substring's offset, zsh's flags (``(l:…:)``, ``(e)``) and ``${!…}``, and the whole of a command
    whose arguments are numbers (``let``, ``[[ … -eq … ]]``, ``printf %d``, ``shift``, ``print -C``); all of it
    once the command declares an integer or float variable, whose assignments are arithmetic."""
    if _INTEGER_DECLARED.search(shell):
        return shell
    out = []
    for m in re.finditer(r"\(\(|\$\[|(?<=[A-Za-z0-9_}])\[|\$\{", shell):
        i = m.start()
        if m[0] == "${":
            inner = shell[i : _closing(shell, i + 1)]
            if re.match(r"\$\{(?:!|\([^)]*[eP])", inner):
                out.append(inner)  # `${!x}`, `${(e)x}`, `${(P)x}`: the value is read again
                continue
            flags = re.match(r"\$\{\(([^)]*)\)", inner)
            if flags is not None:
                out.append(flags[1])
            offset = re.match(r"\$\{(?:\([^)]*\))?[#^=~+]*[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?:(?![-+=?])", inner)
            if offset is not None:
                out.append(inner[offset.end() :])
        else:
            out.append(shell[i : _closing(shell, i + (1 if m[0] == "$[" else 0))])
    out += [seg for seg in re.split(r"[;&|\n]", shell) if _ARITH_ARGUMENT.search(seg) or _PRINTF_NUMERIC.search(seg)]
    return "\n".join(out)


_Facts = tuple[
    bool, bool, set[str], set[str], dict[str, list[str]], dict[str, set[str]], dict[str, list[str]], bool, set[str]
]


def _arith_facts(text: str) -> _Facts:
    return _arith_facts_for(text, _STATE.get("redefined", frozenset()))


@functools.lru_cache(maxsize=4096)
def _arith_facts_for(text: str, redefined: frozenset[str]) -> _Facts:
    """What ``text`` tells about setting PATH through a value read as arithmetic (``x=PA''TH=1; (( x ))``,
    round 3 of #879): whether it reads a value as arithmetic; whether a value it gives could spell a PATH
    assignment (:func:`_forms_path`); the variables it sets to a value the gate can't read (``$'…'``, a command's
    output, another variable, ``read``, ``printf -v``); the names arithmetic reads (:func:`_arith_reads`); and the
    literal pieces of each variable's values, since arithmetic reads a name's value as arithmetic in turn. Then,
    for a value set from line numbers (:func:`_line_number_subs`), the variables that must hold a literal word for
    it to be read, and each variable's values as written, to check that.

    Only what the shell reads as shell counts (round 4): not a here-document's body but for the expansions an
    unquoted delimiter runs, not single-quoted text, and double-quoted text only where it expands, so a program
    handed to ``python3 -``, ``-c`` or ``<<<`` is data. Values are read from the shell's words, quotes taken off
    and pieces joined (``x='PA'"TH=1"``), array elements, ``for`` items and ``${x:=…}`` too."""
    shell, bodies = _split_heredocs(text)
    live = list(shell)
    for a, b in _quoted_spans(shell):
        if not (shell[a] == '"' and "$" in shell[a:b]):
            live[a:b] = "\0" * (b - a)
    masked = "".join(live)
    printf = any(
        _PRINTF_NUMERIC.match(shell, m.start()) for m in re.finditer(r"(?:^|(?<=[\s;&|(){}`]))print(?:f)?\b", masked)
    )
    context = bool(_ARITH_CONTEXT.search(masked) or printf)
    context = context or any(expands and _BODY_ARITH.search(body) for body, expands in bodies)
    risky = False
    unread: set[str] = set()
    inputs: set[str] = set()  # of those, set from input: a command's output, `read`, `printf -v` (round 5 of #840)
    assigned: dict[str, list[str]] = {}
    needs: dict[str, set[str]] = {}
    written: dict[str, list[str]] = {}

    def judge(name: str, raw: str) -> None:
        nonlocal risky
        elements = [w for _at, w in _shell_words(raw[1:-1])] if raw.startswith("(") else [raw]
        for element in elements:
            written.setdefault(name, []).append(element)
            parts = _value_parts(element)
            plain, files = _line_number_subs(element)
            if files:
                needs.setdefault(name, set()).update(files)
            # `$?`, `$#`, `$$`, `$!` are numbers the shell sets (round 4 of #840: `code=$?` then `(( code ))`)
            if parts is None or re.search(r"\$(?![(\[?#$!]|$)", plain.replace("$((", "").replace("$[", "")):
                unread.add(name)  # `$'…'`, a command's output, another variable's value: the gate can't read it
                if parts is None:
                    inputs.add(name)  # a command's output or `$'…'`: input, not a value merely unread
            if parts is not None:
                assigned.setdefault(name, []).extend(parts)
                risky = risky or _forms_path(parts)

    words = _shell_words(shell)
    head = True
    for k, (_at, word) in enumerate(words):
        assign = _ASSIGN_WORD.match(word)
        if assign is not None:
            judge(re.match(r"[A-Za-z_][A-Za-z0-9_]*", word)[0], word[assign.end() :])  # type: ignore[index]
        elif head and _unshield(word) in _VALUE_READERS:  # `read x`, `printf -v x …`: a value from input
            args = []
            for _at2, w in words[k + 1 :]:
                if w in _COMMAND_START or w in ("<", ">"):
                    break
                args.append(_unshield(w))
            read_into = {t.split("?")[0] for t in _targets(_unshield(word), args)}
            unread |= read_into
            inputs |= read_into
        elif head and word in ("for", "select") and k + 2 < len(words) and words[k + 2][1] == "in":
            for _at2, w in words[k + 3 :]:
                if w in _COMMAND_START:
                    break
                judge(words[k + 1][1], w)
        head = word in _COMMAND_START_WORDS or (head and assign is not None)
    for m in re.finditer(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::?:?=)", masked):  # `${x:=PATH=1}`
        judge(m[1], shell[m.end() : _closing(shell, m.start() + 1) - 1])
    # Quoted text counts: `printf '%d' x` and `let 'x'` read x.
    reads = _arith_reads(shell) + "".join("\n" + _arith_reads(body) for body, expands in bodies if expands)
    direct = _arith_unreadable(reads)
    return context, risky, unread, set(_IDENTIFIER.findall(reads)), assigned, needs, written, direct, inputs


# Programs that can only print a number, for a value read as arithmetic (review of #840, round 7): wc's counts (of
# its input or files), grep -c, git rev-list --count, date +%s, stat's times and sizes, as a pipeline's last stage.
# One literal file operand of a number producer: no glob (a run may name a file `1+a[$(cmd)]`, and `grep -c x tmp/*`
# prints names beside counts), no quote, no expansion (round 9 of #840).
_NUM_OPERAND = r"[^\s;&|<>()`$*?\[\]{}'\"]+"
_NUMERIC_BODY = re.compile(
    r"\s*(?:(?:[^;&`$()|]|\$(?!\())*\|\s*)?"  # one stage before it, `$x` allowed but no substitution
    r"(?:[A-Za-z_][A-Za-z0-9_]*=[^\s;&|<>()`]*\s+)*"  # `TZ=UTC date +%s`
    r"(?:"
    r"wc(?:\s+-[lcwmL]+)+(?:\s*<\s*" + _NUM_OPERAND + r"|\s+" + _NUM_OPERAND + r")?"
    # grep's count of one file or its stdin; never -r, -H, -l or -L, which print names
    r"|grep(?=(?:\s+-[A-Za-z]+)*\s+(?:-[A-Za-z]*c[A-Za-z]*|--count)(?:\s|$))(?:\s+(?:-[cEFiwvxsPhoaUz]+|--count))+"
    r"\s+(?:-e\s+)?(?:'[^']*'|\"[^\"$`]*\"|" + _NUM_OPERAND + r")(?:\s*<?\s*" + _NUM_OPERAND + r")?"
    r"|git\s+rev-list(?:\s+" + _NUM_OPERAND + r")*?\s+--count(?:\s+" + _NUM_OPERAND + r")*"
    r"|date(?:\s+(?:-[A-Za-z]+|\"[^\"`]*\"|'[^']*'|[^\s;&|<>()`'\"+][^\s;&|<>()`]*))*\s+['\"]?\+%s['\"]?"
    r"|stat\s+(?:-c\s*['\"]?%[YXZs]['\"]?|-f\s*['\"]?%[mazc]['\"]?)\s+" + _NUM_OPERAND + r""
    r")"
    r"(?:\s*2>\s*/dev/null)?(?:\s*\|\|\s*(?:true|:|echo\s+['\"]?[0-9]+['\"]?))?\s*"  # `… || true`, `… || echo 0`
)
# What stands for a command's output inside arithmetic when it may print anything (round 8 of #840): always input.
_CMD_OUTPUT = "__scout_cmd_output__"
# `$(< f)` or `$(cat f)` of a literal path, read back.
_FILE_BACK = re.compile(r"\$\(\s*(?:<|cat\s+)\s*([^\s;&|<>()`$\"']+)\s*\)")
# Programs that write files without a redirect: between a script's own write and its read-back, one of these makes
# the file's content unknown.
_OTHER_WRITERS = re.compile(
    r"(?<![\w.-])(?:cp|mv|tee|dd|install|rsync|ditto|sed|perl|python3?|ruby|node|awk|ln)(?![\w.-])"
)


def _numeric_value(value: str) -> bool:
    """Whether a variable's value (as written) is a command's output that can only be a number."""
    if re.fullmatch(r'"?\$\{#[A-Za-z_][A-Za-z0-9_]*(?:\[[@*]\])?\}"?', value.strip()):
        return True  # `${#x}`, `${#a[@]}`: a length
    m = re.fullmatch(r'"?\$\((?!\()(.*)\)"?', value.strip(), re.S)
    return m is not None and bool(_NUMERIC_BODY.fullmatch(m[1]))


def _arith_piece(shell: str, masked: str, a: int, b: int) -> str:
    """``masked[a:b]``, a piece the shell reads as arithmetic, with each command substitution in it put as ``0`` when
    it can only print a number (:data:`_NUMERIC_BODY`) and as :data:`_CMD_OUTPUT` otherwise, and each `${#x}` as
    ``0``: the names inside a substitution are that command's arguments, not arithmetic (round 8 of #840)."""
    out: list[str] = []
    i = a
    while i < b:
        if masked.startswith("$(", i) and not masked.startswith("$((", i):
            end = min(_closing(shell, i + 1), b)
            out.append(" 0 " if _NUMERIC_BODY.fullmatch(shell[i + 2 : end - 1]) else f" {_CMD_OUTPUT} ")
            i = end
        elif masked[i] == "`":
            end = masked.find("`", i + 1)
            end = b if end < 0 or end >= b else end + 1
            out.append(" 0 " if _NUMERIC_BODY.fullmatch(shell[i + 1 : end - 1]) else f" {_CMD_OUTPUT} ")
            i = end
        else:
            m = re.compile(r"\$\{#[A-Za-z_][A-Za-z0-9_]*(?:\[[@*]\])?\}").match(masked, i)
            if m is not None and m.end() <= b:
                out.append(" 0 ")
                i = m.end()
            else:
                out.append(masked[i])
                i += 1
    return "".join(out)


_GUARD_DIGITS = r"""['"]?\^\[(?:0-9|\[:digit:\])\]\+\$['"]?"""
# Only `exit` stops a script run as a program: at its top level `return` fails and the script goes on (round 9).
_GUARD_EXITS = r"exit(?:\s+(?:[0-9]+|\$\?))?"


def _exits(body: str) -> bool:
    """Whether ``body`` (a guard's failure branch) runs `exit` unconditionally in the current shell: a command of
    its own (after `;` or a newline, never after `&&`, `||` or in a pipe), with no condition, loop, subshell or
    substitution before it in the branch (round 9 of #840: `{ false && exit 1; }` stops nothing)."""
    for k, seg in enumerate(re.split(r"[;\n]", body)):
        if re.fullmatch(r"\s*" + _GUARD_EXITS + r"\s*", seg):
            before = ";".join(re.split(r"[;\n]", body)[:k])
            return not re.search(r"(?<![\w$-])(?:if|while|until|for|select|case)(?![\w-])|[()`]", before)
    return False


def _first_in_list(masked: str, start: int) -> bool:
    """Whether the command at ``start`` begins its and-or list: nothing but a `;`, a newline or the text's start
    before it (round 9: in `true || [[ … ]] || exit` the test never runs)."""
    before = masked[:start].rstrip(" \t")
    return not before or before[-1] in ";\n"


def _ends_list(masked: str, end: int) -> bool:
    """Whether the and-or list ends at ``end`` in the current shell: a `;`, a newline or the text's end next, never
    a pipe or `&` (round 9: `… || exit 1 | cat` exits a pipeline's subshell)."""
    after = masked[end:].lstrip(" \t")
    return not after or after[0] in ";\n" and not after.startswith(";;")


def _top_level(text: str, pos: int) -> bool:
    """Whether ``pos`` in ``text`` (comments and single-quoted text already blanked) sits outside every block:
    no open `if`, `case`, `do`, `{`, subshell or command substitution, so what runs there runs on every path."""
    prefix = text[:pos]
    depth = 0
    for m in re.finditer(r"(?<![\w$-])(if|fi|case|esac|do|done)(?![\w-])|(?:^|(?<=[\s;&|]))([{}])(?=[\s;]|$)", prefix):
        word = m[1] or m[2]
        depth += 1 if word in ("if", "case", "do", "{") else -1
    if depth > 0:
        return False
    for m in re.finditer(r"\((?!\()", prefix):
        if prefix[m.start() - 1 : m.start()] == "(":
            continue
        if _closing(text, m.start()) > pos:
            return False
    return True


def _digit_guarded(text: str, name: str) -> bool:
    """Whether ``text`` stops unless ``name``'s value is digits only, before reading it as arithmetic (round 8 of
    #840): `[[ $x =~ ^[0-9]+$ ]] || exit`, `if ! [[ … ]]; then …; exit; fi`, `case $x in *[!0-9]*) …; exit ;; esac`,
    at the top level, with no arithmetic read of ``name`` before it. A failure branch that only warns guards
    nothing, nor one in a block, a subshell, a function or a here-document's body."""
    shell = _strip_comments(_split_heredocs(text)[0])
    blank = list(shell)
    for a, b in _quoted_spans(shell):
        if shell[a] == "'" and not re.fullmatch(r"'[\^\[\]:0-9a-z+$!*]*'", shell[a:b]):
            blank[a:b] = " " * (b - a)
    masked = "".join(blank)
    ref = r'"?\$\{?' + re.escape(name) + r'\}?"?'
    test = r"\[\[\s*" + ref + r"\s*=~\s*" + _GUARD_DIGITS + r"\s*\]\]"
    negated = r"(?:!\s*" + test + r"|\[\[\s*!\s*" + ref + r"\s*=~\s*" + _GUARD_DIGITS + r"\s*\]\])"
    branch = r"(?:" + _GUARD_EXITS + r"|\{(?P<body>[^{}]*)\})"
    empty = r"""(?:''|""|)"""
    first_arm = r"\(?\s*(?:" + empty + r"\s*\|\s*)?\*\[!0-9\]\*(?:\s*\|\s*" + empty + r")?\s*\)"
    forms = [
        test + r"\s*\|\|\s*" + branch,
        negated + r"\s*&&\s*" + branch,
        r"\bif\s+" + negated + r"\s*;?\s*then\b(?P<then>(?:(?!\b(?:if|fi|else|elif)\b)[\s\S])*?)\bfi\b",
        # The exiting arm must be the first: an earlier one catches the value first (round 9).
        r"\bcase\s+" + ref + r"\s+in\s+" + first_arm + r"(?P<arm>(?:(?!;;)[\s\S])*?);;",
    ]
    # Set again after the guard (`n=$(cat …)`, `read -r n`, `printf -v n`, `for n in`, `mapfile n`): unchecked.
    reset = re.compile(
        r"(?<![\w$-])" + re.escape(name) + r"\+?="
        r"|(?<![\w-])(?:read|mapfile|readarray)\b[^;&|\n]*(?<![\w$-])" + re.escape(name) + r"(?![\w-])"
        r"|(?<![\w-])printf\s+-v\s*" + re.escape(name) + r"(?![\w-])"
        r"|(?<![\w-])(?:for|select)\s+" + re.escape(name) + r"\s+in\b"
    )
    for form in forms:
        for m in re.finditer(form, masked):
            body = m.groupdict().get("body")
            arm = m.groupdict().get("then") or m.groupdict().get("arm")
            if body is not None and not _exits(body):
                continue
            if arm is not None and not _exits(arm):
                continue
            if not _first_in_list(masked, m.start()):
                continue
            end = m.end()
            if m[0].startswith("case"):
                esac = re.compile(r"(?<![\w-])esac(?![\w-])").search(masked, end)
                end = esac.end() if esac else len(masked)
            if not _ends_list(masked, end):
                continue  # `fi | cat`, `esac &`, `|| exit 1 | cat`: the exit is a subshell's
            if not _top_level(masked, m.start()):
                continue
            if name in _IDENTIFIER.findall(_strict_arith_reads(shell[: m.start()])):
                continue  # read before it was checked
            if reset.search(masked, m.end()):
                continue  # set again after it was checked
            return True
    return False


def _self_written_number(text: str, value: str) -> bool:
    """Whether ``value`` (`$(< f)`, `$(cat f)`) reads back a file the same text wrote first with `>` from a numeric
    producer (:data:`_NUMERIC_BODY`), with no other write of it, and no program that writes files, in between."""
    m = _FILE_BACK.search(value)
    if m is None:
        return False
    path = m[1]
    read_at = text.find(value)
    if read_at < 0:
        return False
    target = re.escape(path)
    writes = [w for w in re.finditer(r"([^;&|\n]*?)>\|?\s*" + target + r"(?![\w./-])", text) if w.start() < read_at]
    if not writes or ">>" in text[writes[-1].start() : writes[-1].end()]:
        return False
    last = writes[-1]
    if not _NUMERIC_BODY.fullmatch(last[1].strip()):
        return False
    between = text[last.end() : read_at]
    return not (re.search(r">>?\|?\s*" + target + r"(?![\w./-])", between) or _OTHER_WRITERS.search(between))


# A shell that runs its argument (`bash -c '…'`, `sh -ec '…'`), and the builtins that run theirs as shell.
_SHELL_NAME = r"(?:[\w./-]*/)?(?:ba|z|da|k|mk|y)?sh"
_SHELL_C = re.compile(r"(?<![\w.-])" + _SHELL_NAME + r"(?:\s+[-+][A-Za-z]+)*\s+-[A-Za-z]*c[A-Za-z]*(?:\s|$)")
_EVAL_TRAP = re.compile(r"(?<![\w.-])(?:eval|trap)(?![\w.-])")
_WRAPPERS = frozenset({"env", "command", "exec", "nohup", "sudo", "time", "nice", "builtin", "!"})


def _stage_start(text: str, at: int) -> int:
    return max(text.rfind(c, 0, at) for c in ";&|\n") + 1


def _runs_shell_stdin(stage: str) -> bool:
    """Whether ``stage`` (one command of a pipeline) is a shell that runs its standard input: `bash`, `sh -s`, …,
    or `source`/`.` of /dev/stdin, and no `-c`."""
    words = stage.split()
    while words and (_ASSIGN_WORD.match(words[0]) or words[0] in _WRAPPERS or words[0].startswith("-")):
        words = words[1:]
    if not words:
        return False
    first = words[0].strip("'\"")
    if first in ("source", ".") and len(words) > 1 and words[1].strip("'\"") in ("/dev/stdin", "/proc/self/fd/0"):
        return True
    return bool(re.fullmatch(_SHELL_NAME, first)) and not any(re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", w) for w in words)


def _runs_as_shell(shell: str, at: int) -> bool:
    """Whether the single-quoted text at ``shell[at]`` is run as shell: an argument of `eval`, `trap`,
    `bash -c` (and the other shells' `-c`), or a here-string fed to a shell."""
    stage = shell[_stage_start(shell, at) : at]
    if _EVAL_TRAP.search(stage) or _SHELL_C.search(stage):
        return True
    return bool(re.search(r"<<<\s*$", stage)) and _runs_shell_stdin(stage)


def _strict_arith_reads(shell: str, *, expansions_only: bool = False) -> str:
    """The parts of ``shell`` that the shell itself evaluates as arithmetic (round 7 of #840), for whether input
    reaches it: `((…))`, `$((…))`, `$[…]`, an array subscript, a substring's offsets, the operands of a numeric test in
    `[ ]`, `[[ ]]` or `test`, `let`'s arguments, and printf's arguments when its format has a numeric conversion.
    Comments and single-quoted text (another program's, an awk or perl one, a message) are not shell arithmetic,
    unless a shell runs it (round 8: `eval '…'`, `trap '…'`, `bash -c '…'`, `bash <<< '…'`). ``expansions_only``
    reads just what an unquoted here-document's body expands (`$((…))`, `$[…]`, `${x:…}`, `${a[…]}`)."""
    shell = _strip_comments(shell)
    text = list(shell)
    for a, b in _quoted_spans(shell):
        if shell[a] == "'" and (expansions_only or not _runs_as_shell(shell, a)):
            text[a:b] = " " * (b - a)
    masked = "".join(text)
    out: list[str] = []
    pattern = (
        r"\$\(\(|\$\[|\$\{[A-Za-z_][A-Za-z0-9_]*\[|\$\{[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?:(?![-+=?])"
        if expansions_only
        else r"\$?\(\(|\$\[|(?<=[A-Za-z0-9_}])\[|\$\{[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?:(?![-+=?])"
    )
    for m in re.finditer(pattern, masked):
        i = m.start()
        if m[0].startswith("${") and m[0].endswith("["):
            out.append(_arith_piece(shell, masked, m.end(), _closing(masked, m.end() - 1) - 1))
        elif m[0].startswith("${"):
            out.append(_arith_piece(shell, masked, m.end(), _closing(masked, i + 1) - 1))
        else:
            opening = i + (1 if m[0].startswith("$") else 0)
            out.append(_arith_piece(shell, masked, m.end(), _closing(masked, opening)))
    if expansions_only:
        return "\n".join(out)
    numeric = r"-(?:eq|ne|lt|le|gt|ge)"
    for seg in re.split(r"[;&|\n]", masked):
        words = seg.split()
        if not words:
            continue
        if words[0] in ("[", "[[", "test") or "[[" in words:
            for k, w in enumerate(words):
                if re.fullmatch(numeric, w):
                    out += words[max(k - 1, 0) : k] + words[k + 1 : k + 2]
        elif words[0] == "let":
            out += words[1:]
        elif words[0] == "printf":
            raw = seg  # the format is often single-quoted: read it from the unmasked text at the same place
            at = masked.find(seg)
            if at >= 0:
                raw = shell[at : at + len(seg)]
            fmt = re.match(r"\s*printf\s+(?:-v\s+\S+\s+)?(['\"]?)(.*?)\1(?:\s|$)", raw)
            if fmt is not None and re.search(r"%[-+ #0-9.*]*[diouxXc]", fmt[2]):
                out += words[2:]
    return "\n".join(out)


def _shell_arith_reads(text: str) -> str:
    """:func:`_strict_arith_reads` of ``text`` with its here-documents: a body fed to a shell (`bash <<'EOF'`,
    `cat <<EOF | sh`) read as shell, an unquoted one for the expansions the outer shell runs, a quoted one not."""
    cut, bodies = _split_heredocs(text)
    reads = [_strict_arith_reads(cut)]
    for number, (body, expands) in enumerate(bodies):
        at = cut.find(f"<<__scout_hd_{number}__")
        if at < 0 or not body:
            continue
        start = max(cut.rfind(c, 0, at) for c in ";&\n") + 1
        ends = [e for e in (cut.find(c, at) for c in ";&\n") if e >= 0]
        pipeline = cut[start : min(ends) if ends else len(cut)]
        if any(_runs_shell_stdin(stage) for stage in pipeline.split("|")):
            reads.append(_shell_arith_reads(body))
        elif expands:
            reads.append(_strict_arith_reads(body, expansions_only=True))
    return "\n".join(reads)


def _runs_unknown_shell(text: str) -> bool:
    """Whether ``text`` runs shell text the gate can't read (round 9 of #840): a variable or substitution handed to
    `eval` or a shell's `-c` (`eval "$c"`, `bash -c "$c"`), a process substitution sourced or run (`source <(…)`,
    `bash <(…)`, `bash < <(…)`), or a pipe into a shell reading its stdin (`printf '…' | bash`). A here-document
    fed to a shell is read (:func:`_shell_arith_reads`), not this."""
    cut = _strip_comments(_split_heredocs(text)[0])
    blank = list(cut)
    for a, b in _quoted_spans(cut):
        if cut[a] == "'":
            blank[a:b] = " " * (b - a)
    masked = "".join(blank)
    if re.search(r"(?<![\w.-])eval\s+[^;&|\n]*[$`]", masked):
        return True
    if re.search(_SHELL_C.pattern + r"[^;&|\n]*[$`]", masked):
        return True
    if re.search(r"(?<![\w.-])(?:source|\.|" + _SHELL_NAME + r")\s+(?:<\s*)?<\(", masked):
        return True
    for line in re.split(r"[;&\n]", masked):
        stages = line.split("|")
        if "<<__scout_hd_" in line:
            continue  # a here-document's body is read as shell already
        if len(stages) > 1 and any(_runs_shell_stdin(stage) for stage in stages[1:]):
            return True
    return False


@functools.lru_cache(maxsize=4096)
def _input_arithmetic_for(text: str, redefined: frozenset[str]) -> bool:
    facts = _arith_facts_for(text, redefined)
    strict = _shell_arith_reads(text)
    unknown = _runs_unknown_shell(text)
    if not facts[0] and not strict.strip() and not unknown:
        return False
    if _CMD_OUTPUT in strict:  # `$(( $(python3 -c …) ))`: what a program prints, read as arithmetic
        return True
    written: dict[str, list[str]] = facts[6]
    inputs = set(facts[8]) | (_INPUT_NAMES & facts[3])
    for name in list(inputs):
        values = written.get(name, [])
        # A number producer's output, a file this text wrote from one, or a value checked to be digits: no input.
        if values and all(_numeric_value(v) or _self_written_number(text, v) for v in values):
            inputs.discard(name)
        elif _digit_guarded(text, name):
            inputs.discard(name)
    if not inputs:
        return False
    grown = True
    while grown:  # `m=$n` with n from input: m is input too
        grown = False
        for name, values in written.items():
            if (
                name not in inputs
                and not _digit_guarded(text, name)
                and not (values and all(_numeric_value(v) or _self_written_number(text, v) for v in values))
                and any(
                    re.search(r"\$\{?" + re.escape(source) + r"(?![A-Za-z0-9_])", value)
                    for value in values
                    for source in inputs
                )
            ):
                inputs.add(name)
                grown = True
    if unknown:
        return True  # shell text the gate can't read runs while a value from input is in scope
    reached = set(_IDENTIFIER.findall(strict))
    todo = list(reached)
    while todo:  # `y=$x; (( y ))` reads x's value too
        for part in facts[4].get(todo.pop(), []):
            for name in _IDENTIFIER.findall(part):
                if name not in reached:
                    reached.add(name)
                    todo.append(name)
    return bool(inputs & reached)


def _input_arithmetic(text: str) -> bool:
    """Whether ``text`` reads as arithmetic (:func:`_strict_arith_reads`) a value that came from input: a command's
    output (`$(cat f)`, `$(< f)`), `read` (any options, from any input), `printf -v`, a file's line numbers, by name
    or through another variable. Not a number producer's output, a file the text wrote from one and reads back, or a
    value checked to be digits only (round 7 of #840)."""
    return _input_arithmetic_for(text, _STATE.get("redefined", frozenset()))


def _arith_through_value(texts: list[str]) -> bool:
    """Whether the command may set PATH through a value read as arithmetic (:func:`_arith_facts`): it reads some
    value as arithmetic, and a value could spell a PATH assignment, or one the gate can't read reaches arithmetic,
    by name or through another variable's value. Facts come from every text at once: a nested shell reads the
    values its parent exports."""
    _STATE["redefined"] = _redefined_producers(texts)
    # Whether what reaches arithmetic is input (a command's output, a file's line, `read`) or a literal that may spell
    # PATH: that stands even in the vault's own scripts (_recordable), where a value the gate merely can't read (an
    # environment default) is recorded (review of #840, round 5).
    _STATE["arith_stands"] = True
    facts = [_arith_facts(text) for text in texts]
    if not any(f[0] for f in facts):
        return False
    if any(f[1] or f[7] for f in facts):  # a risky literal, or `(( $(…) ))`, `(( $1 ))`, `(( x$v ))`
        # A literal that may spell PATH stands anywhere; a value the gate merely can't read stands only where real
        # arithmetic reads input (review of #840, round 8: the wide reader's True stood here before).
        _STATE["arith_stands"] = any(f[1] for f in facts) or any(_input_arithmetic(text) for text in texts)
        return True
    unread = set().union(*(f[2] for f in facts)) | _INPUT_NAMES
    inputs = set().union(*(f[8] for f in facts)) | _INPUT_NAMES
    written: dict[str, list[str]] = {}
    for f in facts:
        for name, values in f[6].items():
            written.setdefault(name, []).extend(values)
    split = any(re.search(r"\bIFS\b", text) for text in texts)
    for f in facts:  # `L=$(grep -n x $F | cut -d: -f1)` reads only when F is set once, to a literal word
        for name, files in f[5].items():
            if split or any(
                v in unread or len(written.get(v, [])) != 1 or not _LITERAL_WORD.fullmatch(written[v][0]) for v in files
            ):
                unread.add(name)
                inputs.add(name)  # line numbers of a file the gate can't name
    assigned: dict[str, list[str]] = {}
    for f in facts:
        for name, parts in f[4].items():
            assigned.setdefault(name, []).extend(parts)
    reached = set().union(*(f[3] for f in facts))
    todo = list(reached)
    while todo:  # `y=x; (( y ))` reads x's value too
        for part in assigned.get(todo.pop(), []):
            for name in _IDENTIFIER.findall(part):
                if name not in reached:
                    reached.add(name)
                    todo.append(name)
    # It stands where real arithmetic reads input (_input_arithmetic), not where #879's wider reader merely may.
    _STATE["arith_stands"] = any(_input_arithmetic(text) for text in texts)
    return bool(unread & reached)


# What a Python venv's activate script holds (`VIRTUAL_ENV=…`, and its `deactivate` function).
_VENV_ACTIVATE = re.compile(
    r"(?m)^\s*VIRTUAL_ENV=.*$[\s\S]*\bdeactivate\s*\(\s*\)|\bdeactivate\s*\(\s*\)[\s\S]*^\s*VIRTUAL_ENV="
)


def _path_facts() -> dict[str, Any]:
    """What the walk's texts so far say about PATH (for _path_word_form), worked out once per state of the texts
    and reused across command words: asking again at each word made a script's text quadratic (review of #840,
    round 4: a 14 KiB script spent 6 s here)."""
    texts: list[str] = _STATE["texts"]
    key = (
        len(texts),
        id(texts[-1]) if texts else 0,
        len(_STATE["bodies"]),
        bool(_STATE.get("sourced")),
        len(_STATE.get("functions", {})),
        len(_STATE.get("aliased", set())),
    )
    cached = _STATE.get("path_facts")
    if cached is not None and cached[0] == key:
        return cached[1]
    # A here-document that expands runs its `${PATH::=…}` and `$[PATH=…]` too: its body is read like a command.
    bodies = [body for body, expands in _STATE["bodies"] if expands and _PATH_WORD.search(body)]
    facts: dict[str, Any] = {
        "flagged": any(_text_has(_FLAGGED_TABLE_KEY, text) for text in texts),
        "bodies": bodies,
        "changed": bool(bodies) or any(_text_has(_PATH_WORD, text) for text in texts),
        "through_value": _arith_through_value(texts),
        "arith_stands": bool(_STATE.get("arith_stands", True)),
        "scanned": None,
    }
    _STATE["path_facts"] = (key, facts)
    return facts


def _path_scanned(facts: dict[str, Any]) -> tuple[list[tuple[str, str]], int, bool, bool]:
    """The texts _path_word_form reads, masked (with whether a shell text turns names off, and whether PATH is set
    once at most), worked out once per _path_facts."""
    if facts["scanned"] is None:
        # Quoted text is data, but for an assignment the shell still makes inside double quotes
        # (`"$a[PATH=5]"`, `"$((PATH=5))"`, `"${PATH::=x}"`): such a text is read as it is.
        scanned = [
            (text, text if _QUOTED_PATH_SET.search(text) and not _QUOTED_PATH_SET.search(masked) else masked)
            for text, masked in _scanned_texts()
        ]
        shell_texts = len(scanned)  # the rest are here-document bodies
        scanned += [(body, body) for body in facts["bodies"]]
        off = any(_TURNS_NAMES_OFF.search(masked) for _text, masked in scanned)
        lone = sum(len(_PATH_SET.findall(masked)) for _text, masked in scanned) <= 1
        facts["scanned"] = (scanned, shell_texts, off, lone)
    return facts["scanned"]


def _path_word_form(words: list[str]) -> str | None:
    """:data:`PATH_FORM` when a command word of ``words`` without a slash may be a program of the run's own: the
    command (any text the walk has read: a nested shell's too) changes PATH or zsh's ``path`` so that a folder the
    run can write, or one the gate can't work out, comes before the folder that holds the word
    (:func:`_path_keeps_git`), or ``hash`` or ``commands[…]`` points the word at such a file. Reserved words,
    builtins and the command's own functions are never looked up, unless the command turns one off."""
    _STATE["path_arith"] = False
    if _env_alt_path(words):
        return PATH_FORM
    if _STATE.get("path_words_off"):
        return None  # inside a venv's activate script (_script_text_escape)
    facts = _path_facts()
    hashed: dict[str, str | None] = _STATE["hashed"]
    if facts["flagged"]:
        hashed = {**hashed, _ANY_WORD: None}  # `commands[(e)ls]=…`: the parser drops the flag, so any word
    changed, through_value = facts["changed"], facts["through_value"]
    if not changed and not hashed and not through_value:
        return None
    allowed = {os.path.normpath(d) for d in (_STATE.get("run_path") or "").split(":") if d.startswith("/")}
    allowed |= set(_SAFE_PATH_DIRS)
    for i in _command_word_indexes(words):
        word = _unshield(words[i])
        if not word or "/" in word or _dynamic(word) or word == _UNKNOWN_READER or _ASSIGN_ANY.match(word):
            continue
        scanned, shell_texts, off, lone = _path_scanned(facts)
        if not off and (word in _NOT_LOOKED_UP or word in _STATE["functions"]):
            continue
        if through_value:
            # By a value read as arithmetic the gate merely can't read: the vault's own records it (_recordable).
            _STATE["path_arith"] = not facts["arith_stands"]
            return PATH_FORM
        if word in hashed or _ANY_WORD in hashed:
            target = hashed.get(word)
            if target is None or not (os.path.dirname(target) in allowed or _run_cant_write(target)):
                return PATH_FORM
            continue  # the table names the file: PATH isn't searched
        if not changed:
            continue
        if any(
            _PATH_WORD.search(masked) and not _path_keeps_git(text, masked, word, lone, body=k >= shell_texts)
            for k, (text, masked) in enumerate(scanned)
        ):
            return PATH_FORM
    return None


def _env_alt_path(words: list[str]) -> bool:
    """Whether a command word of ``words`` is ``env -P <folders> <word>`` (BSD env: look the word up in those
    folders instead of PATH) with a word without a slash, and a folder the run can write or the gate can't work
    out among them (review of #879)."""
    safe = {os.path.normpath(d) for d in (_STATE.get("run_path") or "").split(":") if d.startswith("/")}
    safe |= set(_SAFE_PATH_DIRS)

    def unsafe(value: str) -> bool:
        value = _unshield(value)
        return _dynamic(value) or any(
            not d.startswith("/") or (os.path.normpath(d) not in safe and not _run_cant_write(d))
            for d in value.split(":")
        )

    for i in _command_word_indexes(words):
        if _program(words[i]) != "env":
            continue
        args, j, risky = words[i + 1 :], 0, False
        while j < len(args):
            a = args[j]
            if a == "--":
                j += 1
                break
            split = (
                args[j + 1 : j + 2]
                if a in ("-S", "--split-string")
                else [a.split("=", 1)[1]]
                if a.startswith("--split-string=")
                else [a[2:]]
                if a.startswith("-S")
                else None
            )
            if split is not None:
                # `env -S '-P tmp ls'`: the value is split into words and read on, as env does (round 3 of #879)
                skip = 2 if a in ("-S", "--split-string") else 1
                args = args[:j] + _tokens(_unshield(split[0]) if split else "") + args[j + skip :]
                continue
            if a in ("-C", "--chdir", "-u", "--unset", "-P"):
                if a == "-P":
                    risky = risky or j + 1 >= len(args) or unsafe(args[j + 1])
                j += 2
                continue
            if a.startswith("-") and not a.startswith("--"):
                if "P" in a[1:]:
                    rest = a[a.index("P", 1) + 1 :]
                    risky = risky or unsafe(rest) if rest else risky or j + 1 >= len(args) or unsafe(args[j + 1])
                    j += 1 if rest else 2
                    continue
                j += 1
                continue
            if a.startswith("--") or _ASSIGN_ANY.match(a):
                j += 1
                continue
            break
        if risky and (j >= len(args) or "/" not in _unshield(args[j])):
            return True
    return False


def _record_hashed(words: list[str]) -> None:
    """The names a segment points at a file in the shell's command table: ``hash c=/x``, bash's ``hash -p /x c``,
    zsh's ``commands[c]=/x``. Each with the file, or None where the gate can't work it out."""

    def place(value: str) -> str | None:
        value = _unshield(value)
        return os.path.normpath(value) if value.startswith("/") and not _dynamic(value) else None

    for w in words:
        table = re.match(r"commands\[([^\]]+)\]\+?=", w)
        if table is not None:
            key = table[1].strip("\"'")
            # `commands[$k]=…`, `commands[(e)ls]=…`: a key the gate can't read, so any word (round 3 of #879)
            _STATE["hashed"][_ANY_WORD if _dynamic(key) or key.startswith("(") else key] = place(w[table.end() :])
        elif re.match(r"commands\+?=", w) or re.search(r"\$\{commands\[[^\]]*\]:{0,2}=", w):
            # `commands=(ls tmp/ls)`, `${commands[ls]::=…}`: entries the gate doesn't work out (review of #879)
            _STATE["hashed"][_ANY_WORD] = None
    while words and (words[0] in _KEYWORDS or _ASSIGN_ANY.match(words[0]) or _program(words[0]) in _PREFIX):
        words = words[1:]
    if words and _PATH_SETTER.match(_program(words[0])) and "commands" in (_unshield(a) for a in words[1:]):
        _STATE["hashed"][_ANY_WORD] = None  # `set -A commands …`, `read -A commands`: the whole table
    if not words or _program(words[0]) != "hash":
        return
    args = words[1:]
    for k, a in enumerate(args):
        m = _ASSIGN_ANY.match(a)
        if m is not None:
            _STATE["hashed"][m[1]] = place(a[m.end() :])
        elif not a.startswith("-") and "=" in a and _dynamic(a.split("=", 1)[0]):
            _STATE["hashed"][_ANY_WORD] = None  # `hash $k=/x`: a name built as the command runs
        elif a.startswith("-") and "p" in a[1:] and not a.startswith("--"):
            names = args[k + 2 :]
            if names[:1] in (["--"], ["-"]):
                names = names[1:]  # bash's `hash -p /x -- c`
            for name in names or args[k + 1 :]:
                key = _ANY_WORD if _dynamic(name) else name
                _STATE["hashed"][key] = place(args[k + 1]) if names and key != _ANY_WORD else None
            break


# The vault's commit helper: the one git-* program that isn't git's.
SAFE_COMMIT = "git-safe-commit.sh"
_GIT_INSTALLS = ("/opt/homebrew/Cellar/git/", "/usr/local/Cellar/git/")


def _in_git_core(word: str) -> bool:
    """Whether a program word names a file in git's own libexec folder (``…/libexec/git-core/…``)."""
    return "/git-core/" in word.casefold()


def _home_path(word: str) -> str:
    home = (_STATE["home"] or "").rstrip("/")
    for start in ("~/", "$HOME/", "${HOME}/"):
        if word.startswith(start) and home:
            return home + "/" + word[len(start) :]
    return word


def _is_git_install(path: str) -> bool:
    """A system git, or a file of git's install (its libexec helpers, Homebrew's git keg)."""
    real = os.path.realpath(path)
    return _system_git(path) or "/git-core/" in real or real.startswith(_GIT_INSTALLS)


_GIT_DIGESTS: dict[tuple[str, int, int], str] = {}


def _digest(path: str) -> str | None:
    import hashlib

    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (os.path.realpath(path), st.st_size, st.st_mtime_ns)
    if key not in _GIT_DIGESTS:
        try:
            _GIT_DIGESTS[key] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            return None
    return _GIT_DIGESTS[key]


def _same_as_git(path: str) -> bool:
    """Whether a program file is a system git under another name: the same file, or the same bytes (round 9)."""
    if not os.path.isfile(path) or _is_git_install(path):
        return False
    size = os.path.getsize(path)
    for git in _SYSTEM_GITS:
        try:
            if os.path.samefile(path, git):
                return True
            if os.path.getsize(os.path.realpath(git)) == size and _digest(path) == _digest(os.path.realpath(git)):
                return True
        except OSError:
            continue
    return False


_COPIERS_OF_GIT = {"cp", "install", "ditto", "rsync", "mv", "cat", "dd", "ln", "tee"}


def _git_copy_form(words: list[str]) -> str | None:
    """:data:`GIT_FORM` for a command that copies or links a git binary or git's helpers elsewhere, to run them
    under another name (round 9), else None."""
    from scout.kb import raw_read

    stripped = raw_read._strip(words)
    if not stripped.words or raw_read.fold(_program(_unshield(stripped.words[0]))) not in _COPIERS_OF_GIT:
        return None
    for word in stripped.words[1:]:
        text = _unshield(word)
        if text.startswith("if="):
            text = text[3:]
        if text.startswith("-") or _dynamic(text):
            continue
        path = _home_path(text)
        if os.path.isabs(path) and os.path.lexists(path) and _is_git_install(path):
            return f"{GIT_FORM} (a copy of git)"
    return None


_ARGV0 = re.compile(r"(?<![A-Za-z0-9_])ARGV0(?![A-Za-z0-9_])")


def _argv0_set(masked: str) -> bool:
    """Whether the command sets zsh's ``ARGV0`` (the name the next program runs under: git takes its subcommand from
    it), as PATH is judged: an assignment at a word's start (``ARGV0=x``, ``"ARGV0"=x``), or the name given to a
    builtin that sets it (``typeset ARGV0``). Anywhere else it is a word of data (``git log --grep=ARGV0``)."""
    for m in _ARGV0.finditer(masked):
        before = masked[: m.start()].rstrip("\"'$")
        at_start = not before or before[-1] in " \t\n;&|(){}"
        if at_start and re.match(r"[\"']?(?:\[[^\]]*\])?\+?=", masked[m.end() :]):
            return True
        segment = re.split(r"[;&|\n(){}`]", masked[: m.start()])[-1]
        if _PATH_SETTER.search(segment) or re.search(r"(?:^|\s)env(?:\s|$)", segment):
            return True
    return False


def _array_set(name: str) -> bool:
    """Whether the command makes ``name`` an array (``A=(…)``, ``A+=(…)``, ``set -A``, ``read -A``/``-a``…), whose
    value the gate doesn't keep as words."""
    text = _STATE["command"]
    n = re.escape(name)
    return bool(
        re.search(rf"(?<![\w$]){n}(?:\[[^\]]*\])?\+?=\(", text)
        or re.search(
            rf"(?:^|[\s;&|({{])(?:set|read|typeset|declare|local|readonly|vared|zparseopts)\b[^;&|\n]*"
            rf"\s-[A-Za-z]*[aAH][A-Za-z]*\s[^;&|\n]*(?<![\w$]){n}(?!\w)",
            text,
        )
    )


def _git_like_args(args: list[str]) -> bool:
    """Whether a program the gate can't read, given ``args``, may be git running a subcommand: past git's own
    leading options (`-C dir`, `-c k=v`, `--no-pager`, `--git-dir=…`; review of #840, round 10), a git
    subcommand. `push` handed an image name (`registry/img`, no URL) is a container tool's, not git's."""
    from scout.kb import raw_read

    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path") else 1
    if i >= len(args) or raw_read.fold(args[i]) not in _GIT_KNOWN_SUBCOMMANDS:
        return False
    if raw_read.fold(args[i]) == "push" and i == 0:
        operands = [a for a in args[1:] if not a.startswith("-")]
        first = operands[0] if operands else ""
        image = "/" in first and "://" not in first and not first.startswith(("refs/", "/", "./", "../", "~"))
        if image and len(operands) == 1:
            return False
    return True


def _git_allowlist_form(words: list[str]) -> str | None:
    """:data:`GIT_FORM` (with what broke it) for a git call that isn't one of the forms a run may use
    (:mod:`scout.kb.git_allow`), else None. ``words`` are the segment's, quoted glob characters shielded: the
    program git in any spelling (or ``git-<subcommand>``), at most ``-C <dir>`` before the subcommand, and no
    GIT_*/PATH set anywhere in the command. A program the command builds (``$G``) is judged with each value the
    command gives it; one the gate can't know, followed by a git subcommand, is refused."""
    from scout.kb import git_allow, raw_read

    stripped = raw_read._strip(words)
    if not stripped.words:
        return None
    head = stripped.words[0]
    if _dynamic(head):  # pragma: no cover  # defence in depth: #823's walk resolves or records $G first
        for alt in _substitute(head)[:MAX_CHECKED_PATHS]:
            if _dynamic(alt):
                if _git_like_args([_unshield(w) for w in stripped.words[1:]]):
                    return f"{GIT_FORM} (a program the gate can't read)"
                continue
            found = _git_allowlist_form([alt, *stripped.words[1:]])
            if found is not None:
                return found
        return None
    name = raw_read.fold(_program(_unshield(head)))
    if name == "git":
        args = stripped.words[1:]
        while args and _unshield(args[0]) == "git":
            args = args[1:]  # as _git_words reads it
    elif name.startswith("git-") or _in_git_core(_unshield(head)):
        # Any git-* program, or one in git's own libexec folder, is git's (round 9: `git-remote-ext`, `git-subtree`,
        # `git-http-push` by path); the vault's commit helper is the one exception.
        if name == SAFE_COMMIT:
            return None
        if name.startswith("git-credential"):
            return f"{GIT_FORM} (a credential helper: it prints a secret)"
        if not name.startswith("git-"):
            return f"{GIT_FORM} (git's {name})"
        args = [name[4:], *stripped.words[1:]]
    elif name in _GIT_WRAPPERS:  # `nohup git …`, `find … -exec git …`
        for at, word in enumerate(stripped.words[1:], 1):
            inner = raw_read.fold(_program(_unshield(word)))
            if inner == "git" or (inner.startswith("git-") and inner != SAFE_COMMIT) or _in_git_core(_unshield(word)):
                if name in ("xargs", "parallel"):  # pragma: no cover  # defence in depth: _strip takes xargs first
                    return f"{GIT_FORM} (words from {name})"  # its input becomes git's options
                return _git_allowlist_form(stripped.words[at:])
        return None
    elif "/" in head and not _dynamic(head) and _same_as_git(_home_path(_unshield(head))):
        return f"{GIT_FORM} (a copy of git under another name)"  # round 9: `cp git $OUT/g; $OUT/g push`
    else:
        return None
    if stripped.fed:
        return f"{GIT_FORM} (words from xargs)"  # its input becomes git's options
    scanned = _scanned_texts()
    if any(_GIT_ENV_TEXT.search(masked) or _argv0_set(masked) for _text, masked in scanned):
        return f"{GIT_FORM} (GIT_*, an editor or pager, or the command table set)"
    if any(_PATH_WORD.search(masked) and not _path_keeps_git(text, masked) for text, masked in scanned):
        return f"{GIT_FORM} (PATH set to where another git may run)"
    i = 0
    if [_unshield(a) for a in args] == ["--version"]:
        return None
    while i < len(args) and _unshield(args[i]) in ("-C", "--no-pager"):
        i += 2 if _unshield(args[i]) == "-C" else 1
    if i >= len(args):
        return f"{GIT_FORM} (no subcommand)" if i == 0 else None
    sub = _unshield(args[i])
    listed = sub in git_allow.ALLOWED or sub in git_allow.ENGINE_SUBCOMMANDS
    if sub.startswith("-") or _dynamic(sub) or not listed:
        return f"{GIT_FORM} ({sub.split('=', 1)[0] if sub.startswith('-') else 'git ' + sub})"

    def dynamic(word: str) -> bool:
        return _dynamic(word) or word[:1] in "*?[{"

    def expand(word: str) -> list[str] | None:
        if word[:1] in "*?[{":
            return None  # a glob or brace list may match (or make) a word like `-p`
        if word[:1] not in "$`":
            return [_unshield(word)]  # it starts with a letter of its own: no option, whatever follows
        names = [m[1] or m[2] for m in _VAR.finditer(word)] + [m[1] for m in _PARAM.finditer(word)]
        if any(_array_set(name) for name in names):
            return None  # zsh hands each element over as a word of its own: `A=(-p x); git log $A`
        out: list[str] = []
        for alt in _substitute(word)[:MAX_CHECKED_PATHS]:
            if _dynamic(alt):
                return None
            out += [w for w in re.split(r"[\s()]+", _unshield(alt)) if w]
        return out

    reason = git_allow.judge(sub, args[i + 1 :], dynamic=dynamic, expand=expand, plain=_unshield)
    if reason is not None and _engine_kind(sub, args[i + 1 :], record=True) is not None:
        return None  # the engine-change flow: the gate checks the repository it runs in (git_read.GitRead.engine)
    if reason is not None and sub == "commit" and _vault_commit(args[i + 1 :]):
        return None  # a commit in the vault's repository: the gate checks where (git_read.GitRead.vault_only)
    if reason is not None and sub not in git_allow.ALLOWED:
        return f"{GIT_FORM} (git {sub})"
    return None if reason is None else f"{GIT_FORM} ({sub} {reason})"


def _plain_args(args: list[str]) -> list[str] | None:
    """A call's words (shielded) as git gets them, with the command's variables put in; None when one has more than
    one value."""
    words: list[str] = []
    for word in args:
        alts = _substitute(word)
        if len(alts) != 1:
            return None
        words.append(_unshield(alts[0]))
    return words


def _vault_commit(args: list[str]) -> bool:
    from scout.kb import git_allow

    words = _plain_args(args)
    return words is not None and git_allow.vault_commit(words)


def _engine_kind(sub: str, args: list[str], *, record: bool = False) -> str | None:
    """:func:`scout.kb.git_allow.engine_form` for a call's words (shielded), with the command's variables put in. A
    clone's folder must be in ~/.scout-worktrees (``record``: kept for the calls after it in the command)."""
    from scout.kb import git_allow

    words = _plain_args(args)
    if words is None:
        return None
    kind = git_allow.engine_form(sub, words)
    if kind != git_allow.CLONE:
        return kind
    dest, home = words[-1], _STATE["home"]
    if not home:
        return None
    for start in ("~/", "$HOME/", "${HOME}/", home.rstrip("/") + "/"):
        if dest.startswith(start + git_allow.WORKTREES + "/"):
            rest = dest[len(start) + len(git_allow.WORKTREES) + 1 :]
            break
    else:
        return None
    if not rest or "$" in rest or any(part in ("", ".", "..") for part in rest.rstrip("/").split("/")):
        return None
    if record:
        _STATE["engine_clones"].append(f"{home.rstrip('/')}/{git_allow.WORKTREES}/{rest}")
    return kind


def _local_path(word: str) -> bool:
    """A push or fetch destination that is a folder on this disk, not a remote's name or a URL."""
    return word.startswith(("/", ".", "~", "$")) or ("/" in word and ":" not in word) or word.startswith("file:")


def _link_targets(words: list[str], cwd: str) -> list[str]:
    """The targets an ``ln`` call links to, each placed from the session's folder (as run_escape keeps folders):
    a relative target is from the link's folder (``cd ~ && ln -s Vault V2`` links ~/V2 to ~/Vault)."""
    from scout.kb import raw_read

    stripped = raw_read._strip(words)
    if not stripped.words or raw_read.fold(raw_read._command_name(stripped.words[0])) != "ln":
        return []
    plain = [w for w in stripped.words[1:] if not w.startswith("-")]
    if not plain:
        return []
    targets, link = (plain[:-1], plain[-1]) if len(plain) > 1 else (plain, "")
    folder = cwd
    if link.endswith("/"):
        folder = _into(cwd, link)
    elif "/" in link:
        folder = _into(cwd, link.rsplit("/", 1)[0] or "/")
    out = []
    for target in targets:
        for one in _substitute(target):
            out.append(one if one.startswith(("/", "~", "$")) else (folder + one if folder else one))
    return out


def _changes_folders(words: list[str]) -> str:
    """ "vault-copy" for a git call that copies the repository the command runs in (``git worktree add``, ``git
    clone .``, with no -C or --git-dir), "changed" for any other that moves, links or copies folders, else ""."""
    from scout.kb import git_read, raw_read

    stripped = raw_read._strip(words)
    if not stripped.words:
        return ""
    if raw_read._command_name(stripped.words[0]) in _FOLDER_CHANGERS:
        return "changed"
    git = _git_words(stripped.words)
    if git is None:
        return ""
    chdirs, git_dir, _work_tree, at = git_read.split_global(git)
    if at >= len(git):
        return ""
    here = not chdirs and git_dir is None
    plain = [a for a in git[at + 1 :] if not a.startswith("-")]
    sub = raw_read.fold(git[at])
    # A bundle of the repository, or a push of it into a folder (`git push /x/b.git HEAD`), copies it too.
    if here and sub == "bundle" and [raw_read.fold(w) for w in plain[:1]] == ["create"]:
        return "vault-copy"
    if here and sub == "push" and plain[:1] and _local_path(plain[0]):
        return "vault-copy"
    if sub not in _GIT_FOLDER_CHANGERS:
        return ""
    if here and sub == "worktree" and [raw_read.fold(w) for w in plain[:1]] == ["add"]:
        return "vault-copy"
    if here and sub == "clone" and plain[:1] and plain[0].rstrip("/") in (".", "..", "./.git", ".git"):
        return "vault-copy"
    return "changed"


def _unshield(word: str) -> str:
    return "".join(UNSHIELD.get(c, c) for c in word)


def _replace_string(words: list[str]) -> str | None:
    """The word ``xargs -I`` (``-J``, ``-i``, ``--replace``) or ``parallel`` swaps each input line in for."""
    for i, word in enumerate(words):
        base = _program(word)
        if base == "parallel":
            return "{}"
        if base != "xargs":
            continue
        for j, flag in enumerate(words[i + 1 :], start=i + 1):
            if flag in ("-I", "-J") and j + 1 < len(words):
                return words[j + 1]
            if re.fullmatch(r"-[IJ].+", flag):
                return flag[2:]
            if flag in ("-i", "--replace"):
                return "{}"
            if flag.startswith(("--replace=", "-i")):
                return flag.split("=", 1)[1] if "=" in flag else flag[2:]
            if not flag.startswith("-"):
                break
        return None
    return None


# `$OLDPWD` before the command's own first `cd`: a variable it didn't set (unresolved, recorded as unset_variable).
UNKNOWN_OLDPWD = "$__scout_oldpwd__"


# `$PWD` with an operator: `${PWD%/*}`, `${PWD:h}`, `${#PWD}`, zsh's `$PWD:h`.
_PWD_OPERATOR = re.compile(r"\$\{[#!]?PWD(?!\})|\$PWD:[A-Za-z]")


def _put_pwd(word: str, where: str, oldpwd: str | None = None) -> str:
    """``$PWD`` is the folder the command runs in, not the hook's: ``where`` from the session's cwd (``.`` and
    ``./docs`` stay relative, so the gate joins them to it). ``$OLDPWD`` is the folder before the command's last
    ``cd`` (``oldpwd``), unknown before its first."""
    if "PWD" not in word:
        return word
    if any(m in where for m in (MATCH, MATCH_FOLDER, MATCH_NAME)) and _PWD_OPERATOR.search(word):
        # A find's folder (an -execdir command's) is the gate's to put in, after the shell has run: what an
        # operator makes of it (`${PWD%/*}`, zsh's `$PWD:h`) is unknown (review of #855, round 5).
        return UNSEEN_INPUT

    def form(folder: str) -> str:
        # A find's match folder (an -execdir command's) is a place of its own, the gate's to put in, as `/` is.
        placed = folder.startswith(("/", "~", MATCH, MATCH_FOLDER, _UNKNOWN_CWD))
        return folder.rstrip("/") if placed else ("./" + folder).rstrip("/")

    values = {"PWD": form(where), "OLDPWD": None if oldpwd is None else form(oldpwd)}

    def op(m: re.Match[str]) -> str:
        if m[1] not in values:
            return m[0]
        value = values[m[1]]
        if value is None:
            return UNKNOWN_OLDPWD
        found = param_value(value, m[2] or m[4], m[3] if m[2] else m[5])
        return SUBST if found is None else found

    def one(m: re.Match[str]) -> str:
        name = m[1] or m[2]
        if name not in values:
            return m[0]
        value = values[name]
        return UNKNOWN_OLDPWD if value is None else value

    return _VAR.sub(one, _PARAM.sub(op, word))


def _tilde_dirs(word: str) -> str:
    """``~+`` is ``$PWD`` and ``~-`` is ``$OLDPWD`` (bash and zsh), not a user named ``+`` or ``-``."""
    return re.sub(r"^~([+-])(?=/|$)", lambda m: "$PWD" if m[1] == "+" else "$OLDPWD", word)


def _into(cwd: str, dest: str) -> str:
    """The folder ``cd dest`` from ``cwd`` (both as run_escape keeps them: "" is the session's) leaves, as zsh
    keeps it: logically, ``..`` taking off the last name typed (``cd lnk; cd ..`` is back where it started, not in
    the link target's parent). A path holding a placeholder is kept as written."""
    if dest == "-":
        return ""
    joined = dest if dest.startswith(("/", "~", MATCH, MATCH_FOLDER)) else cwd + dest
    found = any(m in joined for m in (MATCH, MATCH_FOLDER, MATCH_NAME))
    if found and ("$" in joined or "`" in joined):
        # Below a find's match with an expansion the gate can't put in (`cd "${0%/*}/.."` in an -execdir
        # command): where it lands is unknown (review of #855, round 4).
        return UNPLACED_CWD
    if "$" in joined or "`" in joined or found:
        # A find's match or its folder (an -execdir command's own): the gate puts in where it is, and a `..`
        # after it climbs from there (`-execdir sh -c 'cd ..; cp x .zshrc'`: review of #855, round 3).
        return joined.rstrip("/") + "/"
    folder = posixpath.normpath(joined)
    return "" if folder == "." else folder.rstrip("/") + "/"


# The folder after a `cd` the gate can't place (a stack entry, `cd OLD NEW`, a bare `pushd`, a `~` form):
# every relative path read from it is unresolved.
UNPLACED_CWD = SUBST + "/"


# `$(pwd)`, `$(pwd -L)`, `` `pwd -P` ``: the shell's folder, as `$PWD` (-P's links resolved, as the gate does).
_PWD_SUBST = re.compile(r"\$\(\s*pwd(?:\s+-[LP])?\s*\)|`\s*pwd(?:\s+-[LP])?\s*`")


def _cd_into(cwd: str, oldpwd: str | None, words: list[str]) -> str:
    """Where ``cd``/``pushd``/``chdir`` ``words[1:]`` leaves the shell, as :func:`_into` keeps it, or
    :data:`UNPLACED_CWD` for a form the gate can't place."""
    args = words[1:]
    flags = [w for w in args if w in ("-L", "-P", "-e", "-@", "-q", "-s")]
    rest = [w for w in args if w not in flags]
    if rest[:1] == ["--"]:
        rest = rest[1:]
    if (words[0] == "pushd" and not rest) or len(rest) > 1 or any(re.fullmatch(r"[+-]\d+", w) for w in rest):
        return UNPLACED_CWD
    # `$(pwd)`, `$(pwd -P)` and `$PWD` are the folder it is in (an -execdir command's own: review of #855,
    # round 4), not the hook's.
    word = _PWD_SUBST.sub("$PWD", rest[0]) if rest else "~"
    dest = _put_pwd(_substitute(word)[0], cwd, oldpwd) if rest else "~"
    if dest == "-":
        return oldpwd or ""
    if dest.startswith("~") and dest != "~" and not dest.startswith("~/"):
        return UNPLACED_CWD  # `~+`, `~-`, `~1`, a named folder
    return _into(cwd, dest)


# The options zsh's and bash's `cd`/`pushd` take before the folder (`-q -s -L -P`, bash's `-e -@`); a stack entry.
_CD_OPTIONS = re.compile(r"-[qsLPe@]+")
_STACK_ENTRY = re.compile(r"[+-]\d+")
# How many other folders a command's shell may be in (after refused `cd`s) before it is too complex to check.
MAX_FOLDERS = 8


def _placed(word: str, cwd: str) -> str:
    return word if word.startswith(("/", "~", "$")) else cwd + word


# The options of mkdir and install whose value is the next word (or the rest of the word): a mode, owner, group or
# target folder, never a folder made.
_MADE_VALUES = {"mkdir": "m", "gmkdir": "m", "install": "mogtS"}
_MADE_LONG_VALUES = ("--mode", "--owner", "--group", "--target-directory", "--suffix")


def _split_options(args: list[str], takes: str) -> tuple[list[str], list[str]]:
    """A command's options and operands: the short options in ``takes`` (and their long forms) take a value, which
    is neither; every word after ``--`` is an operand."""
    options: list[str] = []
    plain: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            plain += args[i + 1 :]
            break
        if not a.startswith("-") or a == "-":
            plain.append(a)
        elif a.startswith("--"):
            options.append(a)
            i += takes != "" and a in _MADE_LONG_VALUES  # `--mode 755`; `--mode=755` holds its value
        else:
            options.append(a)
            at = next((k for k, c in enumerate(a[1:], 1) if c in takes), None)
            i += at is not None and at == len(a) - 1  # `-m 755`, `-pm 755`; `-m755` holds its value
        i += 1
    return options, plain


def _made_folders(words: list[str], cwd: str) -> list[tuple[str, bool]]:
    """The folders a command surely leaves there, each with whether what's below it counts as made too: a ``mkdir``
    operand the shell can make (:func:`_makes`: not below, it makes them empty; ``install -d`` too), and a copy's,
    move's or link's last operand when what it copies, moves or links to is a folder. A source or link target that
    isn't there makes nothing, nor does a hard link. (A run's ``git clone`` and ``worktree add`` are refused
    outright.)"""
    from scout.kb import raw_read

    stripped = raw_read._strip(words)
    if not stripped.words:
        return []
    name = raw_read._command_name(stripped.words[0])
    options, plain = _split_options(stripped.words[1:], _MADE_VALUES.get(name, ""))

    def placed(word: str) -> list[str]:
        return [posixpath.normpath(_placed(one, cwd)) for one in _substitute(word)] if word else []

    def has(letter: str, long: str) -> bool:
        return any(o == long or re.fullmatch(rf"-[A-Za-z]*{letter}[A-Za-z]*", o) for o in options)

    if name in ("mkdir", "gmkdir") or (name == "install" and has("d", "--directory")):
        parents = name == "install" or has("p", "--parents")
        return [(one, False) for word in plain for one in placed(word) if _makes(one, parents)]
    if name not in _FOLDER_CHANGERS or len(plain) < 2:
        return []
    sources, dest = plain[:-1], plain[-1]
    if name == "ln":
        if not has("s", "--symbolic"):
            return []  # a hard link to a folder is refused
        # A relative target is read from the link's own folder.
        there = posixpath.dirname(placed(dest)[0]) if placed(dest) else cwd
        sources = [s if s.startswith(("/", "~", "$")) else posixpath.join(there, s) for s in sources]
    if not all(_FOLDER is not None and _FOLDER(one) is True for s in sources for one in placed(s)):
        return []
    return [(one, True) for one in placed(dest)]


def _makes(path: str, parents: bool) -> bool:
    """Whether ``mkdir`` (``-p``: ``parents``) leaves a folder at ``path``, as the gate's ``makes`` reads the disk;
    without it, or for a path it can't work out, the gate doesn't count on it."""
    makes = _STATE.get("makes")
    return bool(makes is not None and makes(path, parents) is True)


def _gone_key(raw: str) -> str:
    """A path as the gate places it (variables and ``~`` filled in), to match a removed folder against."""
    place = _STATE.get("place")
    placed = place(raw) if place is not None and raw else None
    return posixpath.normpath(placed or raw or ".")


def _removed_folders(words: list[str], cwd: str) -> list[tuple[str, bool]]:
    """What a command may remove, each with whether only what's below it goes: ``rm``/``rmdir``/``unlink``'s operands
    and a move's sources; a glob's fixed folder loses what's below it (``rm -rf out/*``)."""
    from scout.kb import raw_read

    stripped = raw_read._strip(words)
    if not stripped.words:
        return []
    name = raw_read._command_name(stripped.words[0])
    plain = [w for w in stripped.words[1:] if not w.startswith("-")]
    if name in ("rm", "grm", "rmdir", "grmdir", "unlink"):
        gone = plain
    elif name in ("mv", "gmv"):
        gone = plain[:-1]
    else:
        return []
    out: list[tuple[str, bool]] = []
    for word in gone:
        for one in _substitute(word):
            at = re.search(r"[*?\[]", one)
            if at is None:
                out.append((_gone_key(_placed(one, cwd)), False))
            else:  # what the glob may match: anything below its fixed folder
                out.append((_gone_key(_placed(posixpath.dirname(one[: at.start()]) or ".", cwd)), True))
    return out


def _is_gone(raw: str) -> bool:
    key = _gone_key(raw)
    return any(key.startswith(g.rstrip("/") + "/") or (not below and key == g) for g, below in _STATE["gone"])


def _record_removed(words: list[str], cwd: str) -> None:
    """Forget the made folders at or below what the command removes, and remember it as gone."""
    removed = _removed_folders(words, cwd)
    for g, below in removed:
        _STATE["made"] = [
            (m, b) for m, b in _STATE["made"]
            if not ((k := _gone_key(m)).startswith(g.rstrip("/") + "/") or (not below and k == g))
        ]  # fmt: skip
    _STATE["gone"].extend(removed)


def _record_made(made: list[tuple[str, bool]]) -> None:
    """Remember what a command made; a folder made inside one it removed earlier may not be there (fail closed)."""
    for path, below in made:
        key = _gone_key(path)
        if any(key.startswith(g.rstrip("/") + "/") for g, _b in _STATE["gone"]):
            continue
        _STATE["gone"] = [(g, b) for g, b in _STATE["gone"] if g != key]
        _STATE["made"].append((path, below))


def _folder_there(raw: str) -> bool:
    """Whether a ``cd`` into ``raw`` lands, as far as the gate can tell: the folder is there (and the command didn't
    remove it first), the command made it first (:func:`_made_folders`, ``$(mktemp -d)``). A path the gate can't
    work out (a substitution, an unset variable) may not be there."""
    if _FOLDER is None:
        return True
    if _is_gone(raw):
        return False
    if MKTEMP_MARK in raw:  # only the very folder a `mktemp -d` here made (not `$D/sub`, not a file it made)
        return posixpath.normpath(raw) in _STATE["mktemps"]
    path = posixpath.normpath(raw)
    for made, below in _STATE["made"]:
        if made == path or made.startswith(path.rstrip("/") + "/") or (below and path.startswith(made + "/")):
            return True
    return _FOLDER(raw) is True


# A command that sets or unsets OLDPWD (`OLDPWD=…`, `export OLDPWD=…`, `unset OLDPWD`, `read OLDPWD`), not one that
# reads it (`$OLDPWD`, `${OLDPWD}`).
_OLDPWD_SET = re.compile(r"(?<![\w${])OLDPWD\b(?!\})")


def _assigned_oldpwd(words: list[str], cwd: str) -> str:
    """Where ``cd -`` goes after a command that changes OLDPWD: the folder ``OLDPWD=…`` (alone, or after
    ``export``/``typeset``/``declare``/``local``) names; :data:`UNPLACED_CWD` after any other change (``unset``,
    ``read``, an assignment for one command), from where ``cd -`` may also stay."""
    rest = words[1:] if words[:1] in (["export"], ["typeset"], ["declare"], ["local"]) else words
    if len(rest) == 1 and rest[0].startswith("OLDPWD="):
        value = _substitute(rest[0].split("=", 1)[1])[0]
        return _into(cwd, value) if value else UNPLACED_CWD
    return UNPLACED_CWD


def _swapped(cwd: str, old: str, new: str) -> str | None:
    """zsh's ``cd old new``: ``$PWD`` with its first ``old`` swapped for ``new`` (None when it has no ``old``)."""
    place = _STATE.get("place")
    pwd = (place(cwd) if place is not None and cwd else None) or (_STATE.get("session_cwd") if not cwd else cwd)
    return pwd.replace(old, new, 1) if pwd and old and old in pwd else None


def _cd_folders(
    words: list[str], cwd: str, oldpwd: str | None, seen: list[str], stack: list[str]
) -> tuple[str, list[str]]:
    """Where a ``cd``, ``chdir``, ``pushd`` or ``popd`` leaves the shell: the folder it names, and the others the
    shell may be in instead. It stays in ``cwd`` when the shell refuses the command: a folder that isn't there (or
    that the command removed, and didn't make first), one the gate can't place, an option ``cd`` doesn't take (zsh
    reads ``-n /x`` as two folders, bash's ``pushd -n`` moves nothing), two folders (zsh swaps one for the other in
    ``$PWD``, or refuses), a stack entry the stack doesn't have, ``cd -`` once ``$OLDPWD`` is unset or gone.
    ``popd``, a stack entry (``pushd +1``, ``cd -2``) and a bare ``pushd`` go to a folder the command was in before:
    any of ``seen``; ``popd`` with an option (``-n``, ``+N``) may stay too. Without the gate's folder check
    (``_FOLDER``) there are no others."""
    known = _FOLDER is not None
    if words[0] == "popd":
        if len(words) > 1:  # `-n`, `+N`, `-N`: it may stay, or go to any folder on the stack
            return cwd, ([*seen] if known else [])
        if stack:  # the folder the last `pushd` that landed left
            return stack[-1], []
        return "", ([cwd, *seen] if known else [])
    args = words[1:]
    if words[0] == "pushd" and args[:1] == ["-n"]:
        return cwd, []  # bash's: the folder goes on the stack, the shell stays (zsh refuses)
    odd = False
    while args and _CD_OPTIONS.fullmatch(args[0]):
        odd = odd or bool(set(args[0]) & set("e@"))  # bash's: to zsh the word is a folder's name
        args = args[1:]
    if args[:1] == ["--"]:
        args = args[1:]
    dests = _substitute(args[0]) if args else ["~"]
    dest = dests[0]
    landed = _cd_into(cwd, oldpwd, words)  # UNPLACED_CWD for a form the gate can't place
    if not known:
        return landed, []
    if not args:
        return landed, ([] if words[0] != "pushd" else [cwd, *seen])
    if len(args) > 1 or odd:
        swapped = _swapped(cwd, args[0], args[1]) if len(args) == 2 and not odd else None
        return landed, [cwd, *([swapped] if swapped else [])]
    if dest == "-":
        if oldpwd == UNPLACED_CWD or (oldpwd and not _folder_there(oldpwd)):
            return landed, [cwd]
        return landed, []
    if _STACK_ENTRY.fullmatch(dest):
        return landed, [cwd, *seen]
    return landed, ([] if all(_folder_there(_placed(d, cwd)) for d in dests) else [cwd])


def _fed_sources(fed: str | None) -> tuple[list[str], list[str]]:
    """What ``xargs`` gets from the segment piped into it: the words ``echo`` or ``printf`` prints, split as
    ``xargs`` splits it; or the folders a lister prints file paths under (``git ls-files docs``, ``find docs``,
    ``grep -l x docs/*.md``, ``rg --files``), each a root it reads below; from anything else, one name the gate
    can't know (:data:`UNSEEN_INPUT`)."""
    if fed is None:
        return [UNSEEN_INPUT], []
    clean, _writes, _reads, strings = _redirects(fed)
    words = _tokens(clean)
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS):
        words = words[1:]
    if strings or _HD_MARK.search(fed) or not words:
        return [UNSEEN_INPUT], []
    name, args = _program(words[0]), words[1:]
    if name not in ("echo", "printf"):
        roots = _listed_roots(name, args, words[0])
        return ([UNSEEN_INPUT], []) if roots is None else ([], roots)
    texts = _fed_texts(fed)
    if not texts:
        return [UNSEEN_INPUT], []
    operands: list[str] = []
    for text in texts:
        exact = _xargs_words(text)
        operands += [UNSEEN_INPUT] if exact is None else exact
        operands += _loose_words(text)  # where the two xargs read it differently
    return list(dict.fromkeys(operands)), []


# What xargs (BSD's and GNU's, between them) cuts its input at with no -0, -d or -I, and a NUL, which no path holds.
_XARGS_BLANKS = " \t\n\v\f\r\0"


def _xargs_words(text: str) -> list[str] | None:
    """``text`` cut into operands as xargs cuts its input with no ``-0``, ``-d`` or ``-I``: at blanks and newlines,
    with its own single and double quotes and backslashes taken off; None when a quote isn't closed on its line
    (xargs refuses that input), so the gate can't know what runs. A NUL is a blank, never part of a name (review of
    #855, round 3)."""
    words: list[str] = []
    word: list[str] = []
    started = False
    quote: str | None = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote is not None:
            if c == quote:
                quote = None
            elif c == "\n":
                return None
            elif c != "\0":
                word.append(c)
        elif c in "'\"":
            quote, started = c, True
        elif c == "\\" and i + 1 < len(text):
            if text[i + 1] not in "\n\0":
                word.append(text[i + 1])
            started = True
            i += 1
        elif c in _XARGS_BLANKS:
            if started:
                words.append("".join(word))
            word, started = [], False
        else:
            word.append(c)
            started = True
        i += 1
    if quote is not None:
        return None
    if started:
        words.append("".join(word))
    return words


def _loose_words(text: str) -> list[str]:
    """``text``'s words read loosely, where BSD's and GNU's xargs differ (a backslash before a newline, one inside
    quotes): every quote and backslash gone, a backslash-newline joining its lines (``.zs\\<newline>hrc`` is
    ``.zshrc``), cut at any blank or NUL (review of #855, round 3)."""
    loose = re.sub(r"[\\'\"]", "", re.sub(r"\\\n", "", text))
    # A NUL cuts a name, or (BSD xargs with no -0) is dropped from it: `.zsh\0rc` is `.zshrc`.
    words = [w for text in (loose, loose.replace("\0", "")) for w in re.split(r"[\s\0]+", text) if w]
    return list(dict.fromkeys(words))


def _fed_texts(fed: str | None) -> list[str]:
    """The text the ``echo`` or ``printf`` piped into a segment prints, as it prints it, else none: what xargs
    reads a whole line (``-I``) or the whole input (``-0``) of, and parallel each line of. zsh's ``echo`` (a run's
    shell) reads backslash escapes with no ``-e``, bash's only with it: with no ``-E``, ``echo``'s text both as
    written and with its escapes read (``echo '/h/.zsh\\x72c'`` prints ``/h/.zshrc`` in zsh: review of #855,
    round 3)."""
    if fed is None:
        return []
    clean, _writes, _reads, strings = _redirects(fed)
    words = _tokens(clean)
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS):
        words = words[1:]
    if strings or _HD_MARK.search(fed) or not words:
        return []
    name, args = _program(words[0]), words[1:]
    if name == "echo":
        escapes: bool | None = None  # -e: read (both shells); -E: as written; neither: zsh reads them, bash not
        newline = True
        while args and re.fullmatch(r"-[neE]+", args[0]):
            for flag in args[0][1:]:  # the last of -e and -E counts
                escapes = True if flag == "e" else False if flag == "E" else escapes
            newline = newline and "n" not in args[0]
            args = args[1:]
        text = " ".join(args)
        end = "\n" if newline else ""
        read = _unescape(text, nul_ends=False) + end
        return [read] if escapes else [text + end] if escapes is False else list(dict.fromkeys([text + end, read]))
    if name == "printf":
        args = args[1:] if args[:1] == ["--"] else args
        printed = _printf(args[0], args[1:]) if args and args[0] != "-v" else None
        return [] if printed is None else [printed]
    return []


# A lister's flags that make it print something other than the paths, as found, of files under its operands.
_FIND_NOT_PATHS = {"-printf", "-fprintf", "-fprint", "-fprint0", "-exec", "-execdir", "-ok", "-okdir", "-ls", "-fls"}


def _listed_roots(name: str, args: list[str], word: str | None = None) -> list[str] | None:
    """The folders (or files) whose files a lister prints the paths of, as they resolve from where it runs;
    None when it isn't one or may print anything else. ``word`` is the command word as written: a bare
    ``find``/``grep`` may be the shell snapshot's bfs/ugrep (raw_read.run_models), and every way it lists counts."""
    from scout.kb import raw_read

    listed = [_lister_roots(model, model_args) for model, model_args in raw_read.run_models(word or name, name, args)]
    if all(roots is None for roots in listed):
        return None
    return list(dict.fromkeys(root for roots in listed if roots is not None for root in roots))


def _lister_roots(name: str, args: list[str]) -> list[str] | None:
    """:func:`_listed_roots` for one program (``bfs`` and ``ugrep`` too)."""
    from scout.kb import raw_read

    if name == "git":
        if args[:1] != ["ls-files"] or any(a == "--full-name" or a.startswith("--format") for a in args):
            return None
        return [a for a in args[1:] if not a.startswith("-")] or ["."]
    if name in ("find", "bfs"):
        if any(a in _FIND_NOT_PATHS or a == "-files0-from" for a in args):
            return None
        return raw_read.read_operands(name, args) or ["."]
    if name in ("grep", "egrep", "fgrep", "rg"):
        flags, _plain = raw_read._split_args(raw_read._operands(name, args))
        short = "l" if name == "rg" else "lL"
        lists = any(
            f in ("--files-with-matches", "--files-without-match") or (name == "rg" and f == "--files")
            or re.fullmatch(rf"-[A-Za-z]*[{short}][A-Za-z]*", f)
            for f in flags
        )  # fmt: skip
        if not lists:
            return None
        return raw_read.read_operands(name, args) or ["."]
    return raw_read.listed_roots(name, args)  # fd, ag -g, ack -f, ugrep -l (#791)


_PRINTF_SPEC = re.compile(r"%(?:%|[-+ #0-9.]*[sbdiu])")


def _printf(fmt: str, args: list[str]) -> str | None:
    """What ``printf fmt args…`` prints, for ``%s``/``%b``/``%d``-style formats; None for any other."""
    fmt = _unescape(fmt, nul_ends=False)
    if "%" in _PRINTF_SPEC.sub("", fmt):
        return None
    out: list[str] = []
    at = 0
    while True:
        used = 0

        def fill(m: re.Match[str]) -> str:
            nonlocal at, used
            if m[0] == "%%":
                return "%"
            value = args[at] if at < len(args) else ""
            at, used = at + 1, used + 1
            return _unescape(value, nul_ends=False) if m[0].endswith("b") else value

        out.append(_PRINTF_SPEC.sub(fill, fmt))
        if not used or at >= len(args):
            return "".join(out)


_ESCAPES = {
    "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
    "\\": "\\", "'": "'", '"': '"', "?": "?",
}  # fmt: skip
_ESCAPE_DIGITS = {"x": (16, 2), "u": (16, 4), "U": (16, 8)}


def _unescape(text: str, *, nul_ends: bool = True) -> str:
    """``text`` with the backslash escapes ``$'…'``, ``printf`` and ``echo -e`` read: ``\\x2d``, ``\\055``, ``\\n``…
    A NUL ends the text, as it does for the shell's words; what a program prints keeps it (``nul_ends=False``:
    ``printf 'a\\0b' | xargs -0`` gets two names)."""
    out: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c != "\\" or i + 1 >= len(text):
            out.append(c)
            i += 1
            continue
        n = text[i + 1]
        if n in _ESCAPES:
            out.append(_ESCAPES[n])
            i += 2
        elif n in _ESCAPE_DIGITS:
            base, width = _ESCAPE_DIGITS[n]
            m = re.match(rf"[0-9a-fA-F]{{1,{width}}}", text[i + 2 :])
            if m is None:
                out.append("\\" + n)
                i += 2
            else:
                out.append(chr(min(int(m[0], base), 0x10FFFF)))
                i += 2 + len(m[0])
        elif n in "01234567":
            m = re.match(r"0?[0-7]{1,3}", text[i + 1 :])
            assert m is not None
            out.append(chr(int(m[0], 8) & 0xFF))
            i += 1 + len(m[0])
        elif n == "c" and i + 2 < len(text):
            out.append(chr(ord(text[i + 2]) & 0x1F))
            i += 3
        else:
            out.append("\\" + n)
            i += 2
    joined = "".join(out)
    return joined.split("\0", 1)[0] if nul_ends else joined


def _ansi_c(command: str) -> str:
    """``command`` with each ``$'…'`` (outside other quotes) decoded into a plain single-quoted word, so
    ``$'knowledge\\x2dbase/x.md'`` is read as ``'knowledge-base/x.md'``. The spans are :func:`_quoted_spans`'s, read
    the zsh way (the shell runs use). An even run of ``$`` before the quote (``$$'…'``) is bash's ``$$`` and a plain
    quote: it is left as written (so :func:`_backgrounds` reads it both ways, #793), and when the quote holds a
    backslash (the two readings end it apart) a run's read fails closed."""
    if "$'" not in command:
        return command
    out: list[str] = []
    at = 0
    for a, b in _quoted_spans(command, even_dollars_escape=True):
        if command[a] != "'":
            continue
        head = command[:a]
        run = len(head) - len(head.rstrip("$"))
        if run and head[: a - run].endswith("\\"):
            run -= 1  # `\$'…'`: the first `$` is a character
        if not run:
            continue
        body = command[a + 1 : b - 1]
        if run % 2 == 0:
            # Left as written, so _backgrounds still reads it both ways (#793); with a backslash inside, the two
            # readings end the quote apart, so a run's read can't be judged.
            if "\\" in body:
                _STATE["unparsed"] = True
            continue
        decoded = _unescape(body)
        out += [command[at : a - 1], "'" + decoded.replace("'", "'\\''") + "'"]
        at = b
    return "".join([*out, command[at:]])


def _destinations(name: str, args: list[str]) -> list[str]:
    """What a copy or move writes: its target, and each source's name inside it (a directory target, or -t DIR)."""
    plain = [a for a in args if not a.startswith("-")]
    target = next((a.split("=", 1)[1] for a in args if a.startswith("--target-directory=")), None)
    for flag, value in zip(args, args[1:], strict=False):
        if flag in ("-t", "--target-directory"):
            target = value
    if target is not None:
        inside = target.rstrip("/")
        return [target, *(f"{inside}/{os.path.basename(src.rstrip('/'))}" for src in plain if src != target)]
    if not plain:
        return []
    last, sources = plain[-1], plain[:-1]
    return [last, *(f"{last.rstrip('/')}/{os.path.basename(src.rstrip('/'))}" for src in sources)]


def _shell_stdin_program(words: list[str]) -> bool:
    """``sh``, ``bash -s``, ``zsh`` with no ``-c`` and no script: it runs its stdin as commands."""
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS or _program(words[0]) in _PREFIX):
        words = words[1:]
    if words and words[0] in ("source", ".") and len(words) > 1:
        # `source /dev/stdin <<EOF`, `. /dev/fd/0`: the shell runs its stdin (review of #817, round 7)
        return words[1] in ("/dev/stdin", "/dev/fd/0", "-") or words[1].startswith("/proc/self/fd/0")
    if not words or _program(words[0]) not in _SHELLS:
        return False
    return _stdin_args_at(words[1:], _program(words[0])) is not None


# A script file that is the shell's own stdin (`sh /dev/stdin a b <<< …`).
_STDIN_FILES = ("/dev/stdin", "/dev/fd/0", "-")


def _stdin_args_at(args: list[str], shell: str = "sh") -> int | None:
    """Where the arguments (``$1``…) start in ``args``, a shell's words, when it runs its stdin as commands, else
    None: no ``-c`` and no script file, or ``-s`` (alone or in a cluster: ``-es``), or the script ``/dev/stdin``.
    Options that take a value are passed with it: ``-o NAME``, ``-O NAME`` (bash), ``--rcfile FILE``,
    ``--init-file FILE`` (review of #855, round 3: ``bash --rcfile /dev/null -s ~/.zshrc`` gave ``$1`` as
    ``/dev/null``)."""
    i, values, stdin = 0, 0, False
    while i < len(args):
        a = args[i]
        if values:  # `-o pipefail`, `-eo pipefail`, `+O extglob`: each o/O in a cluster takes the next word
            values -= 1
            i += 1
            continue
        if a == "--" or a == "-":
            i += 1
            break
        if a in ("--rcfile", "--init-file", "--emulate"):
            i += 2
            continue
        if a.startswith("--"):
            i += 1  # `--norc`, `--login`, `--emulate=sh`
            continue
        if a.startswith(("-", "+")) and len(a) > 1:
            if "c" in a[1:]:
                return None
            stdin = stdin or (a[0] == "-" and "s" in a[1:])
            values = sum(ch in ("o" if shell == "zsh" else "oO") for ch in a[1:])  # zsh's -O takes none
            i += 1
            continue
        break
    if stdin or i >= len(args):
        return i
    if args[i] in _STDIN_FILES or args[i].startswith("/proc/self/fd/0"):
        return i + 1  # `sh /dev/stdin a b`: its arguments follow the script
    return None


def _interpreter_programs(words: list[str], segment: str, herestrings: list[str], fed: str | None) -> list[str] | None:
    """The programs an interpreter call runs from the command itself, else None (not an interpreter, or a file)."""
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS or _program(words[0]) in _PREFIX):
        words = words[1:]
    if not words or not _INTERPRETER.match(_program(words[0])):
        return None
    programs, stdin = _program_flags(_program(words[0]), words[1:])
    if stdin:
        programs += _stdin_programs(segment, herestrings, fed)
    return programs


# A sed script: `s/a/b/`, `s|a|b|g`, `y/ab/cd/`, `/pat/d`, `1d`, `$a\ text`, `/^-$/,/^-$/!s/a/b/`: an address or
# a range of two, maybe `!`, then a command.
_SED_ADDRESS = r"(?:[0-9$]+|/(?:[^/\\]|\\.)*/)"
_SED_SCRIPT = re.compile(
    rf"^\s*(?:{_SED_ADDRESS}(?:\s*,\s*{_SED_ADDRESS})?)?\s*!?\s*"
    r"(?:[{]|s(.).*\1.*\1|y(.).*\2.*\2|[dpqx=gGhHnNDP]\s*(?:[;}]|$)|[aic]\\?)",
    re.S,
)


def _edited_files(args: list[str], script_flags: str) -> list[str]:
    """The files ``sed -i`` / ``perl -i`` edit in place: their operands, not the script (``-e`` values, or the first
    operand when no -e is given), nor ``-i``'s backup suffix (BSD sed's ``-i ''``)."""
    files: list[str] = []
    scripted = False
    skip = False
    for i, a in enumerate(args):
        if skip:
            skip = False
        elif a.startswith("--expression=") or a.startswith("--file="):
            scripted = True
        elif a.startswith("-") and len(a) > 1 and not a.startswith("--"):
            if a[-1] in script_flags:
                scripted, skip = True, True  # -e SCRIPT / -f SCRIPTFILE: the next word isn't edited
            elif a in ("-i", "-I") and i + 1 < len(args) and (args[i + 1] == "" or args[i + 1].startswith(".")):
                skip = True  # a backup suffix
        elif a.startswith("-"):
            continue
        elif not scripted and not files and _SED_SCRIPT.match(a):
            scripted = True  # the script, given as the first operand
        else:
            files.append(a)
    return files


# ln's and mv's options (GNU and BSD) that take a value, and ln's long names, for other_reads._getopt.
_LN_VALUES = {"-t", "--target-directory", "-S", "--suffix"}
_LN_LONGS = frozenset({
    "--symbolic", "--relative", "--force", "--interactive", "--no-dereference", "--no-target-directory",
    "--logical", "--physical", "--backup", "--verbose", "--directory",
})  # fmt: skip
_MV_LONGS = frozenset({
    "--force", "--interactive", "--no-clobber", "--no-target-directory", "--backup", "--verbose", "--update",
    "--strip-trailing-slashes", "--exchange", "--no-copy",
})  # fmt: skip
# The links a command may make (each `ln` operand, each value a loop gives it), the records they and the copies and
# moves of them leave, and the places one path is followed to through them, before a write in it is refused: a link
# whose target holds the link (`ln -sfn l/a l`) leads somewhere new on every hop, and each re-pointed link multiplies
# them (security review of #856, B1, N1). The hook times out at 15 s, and a hook that times out allows the call.
MAX_LINK_FORMS = 256
MAX_MADE_LINKS = 64
MAX_LINK_RECORDS = 512
# The link comparisons one command may make in all (each path a write names, against each record, on each hop):
# a command naming a thousand paths through a re-pointed link is refused rather than outlasting the hook (N1).
MAX_LINK_STEPS = 250_000
# How many entries one command may read looking for links already on disk, for all its copies and moves together;
# past it, what they copy is unknown (review of #856, N2).
MAX_SCANNED_ENTRIES = 4096
# What the shell would still fill in or match in a placed path: a variable or substitution, a glob, a brace, a zsh
# glob group. Such a path may name a made link in a spelling the gate can't see.
_UNPLACED = re.compile(r"[$`*?\[{(]")
# The shell-active glob and brace characters of a link's own name, read on its quote-shielded word (a quoted
# `"b (copy)"` or `"notes [1]"` is literal).
_GLOBBY = re.compile(r"[*?\[{]")
# A command that runs part of itself again or later (a loop, a trap, a function): an extract in it may come before
# a write in the text and still run first.
_REPEATS = re.compile(r"(?:^|[\s;&|({])(?:for|while|until|repeat|select|trap|function|coproc)\b|\(\)\s*\{|\balways\b")
# Programs whose files come from an archive or another host: what they write below a folder can't be known, so a
# link among them can't be either (`tar -xf a.tar -C s && cp x s/l/y`).
_OPAQUE_KINDS = {"tar", "pax", "cpio", "zip", "unzip", "7z", "scp"}
# Joins a link's operands so a loop variable in both takes one value at a time (`ln -s /src/$f /dst/$f`).
_STEP = "\0"

# One link a segment makes, copies or moves: (link, target, relative target, link as spelled, a name the shell
# would still glob, kept where earlier links lead too). See _made_links.
_Made = tuple[str | None, str | None, str | None, str | None, bool, bool]


def _fold(text: str) -> str:
    """One part of a path as a case-insensitive disk compares it (hook_paths' NFC and case-folding)."""
    return unicodedata.normalize("NFC", text).casefold()


def _fold_parts(path: str) -> list[str]:
    return [_fold(p) for p in path.split("/")]


def _made_links(words: list[str], cwd: str, literal: list[str] | None = None) -> list[list[_Made]]:
    """The links a command makes, one list per link it makes (each ``ln`` operand, for each value its variables
    take, in step), each entry ``(link, target, relative, spelled, wild)`` placed from the session's folder by
    :func:`_link_key`: ``ln``/``gln`` (symbolic or hard), ``link`` and ``cp -s``/``-l``. ``relative`` is a symlink's
    relative target, read from the link's own folder wherever the link turns out to be (``ln -r``'s and a hard
    link's are read from the shell's folder, so they are placed already). ``spelled`` is the link before the disk is
    asked (``/tmp/x``, not ``/private/tmp/x``); ``wild``: its name holds a glob or brace the shell expands
    (``literal`` is the segment's quote-shielded words). Where the link lands is a guess when its last operand may be
    a folder (``ln -s a b`` makes ``b``, or ``b/a`` when ``b`` is one): both are kept, as a write through either is
    judged at the target too. With ``-n`` (BSD ``-h``) ``b/a`` is made only in a real folder, never through a link,
    so that guess isn't kept where earlier links lead (``follow``). A link or target the gate can't place is None."""
    from scout.kb.other_reads import _CP_VALUES, _LONGS, AMBIGUOUS, _getopt, _has, _values

    shielded = dict(zip(words, literal, strict=False)) if literal is not None and len(literal) == len(words) else {}
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS or _program(words[0]) in _PREFIX):
        words = words[1:]
    if not words:
        return []
    name, args = _program(words[0]), words[1:]
    name = _GNU_NAMES.get(name, name)
    # (source, [(place, the operands it's spelled from, followed through earlier links)], read the target from the
    # link's folder)
    ops: list[tuple[str, list[tuple[str, list[str], bool]], bool]] = []
    if name == "link":
        plain = [a for a in args if a != "--"]
        ops = [(plain[0], [(plain[1], [plain[1]], True)], False)] if len(plain) == 2 else []
    elif name in ("ln", "cp"):
        takes, longs = (_LN_VALUES, _LN_LONGS) if name == "ln" else (_CP_VALUES, _LONGS["cp"])
        opts, plain = _getopt(args, takes, longs)
        if name == "cp" and not _has(opts, "-s", "--symbolic-link", "-l", "--link", AMBIGUOUS):
            return []
        symbolic = _has(opts, "-s", "--symbolic", "--symbolic-link", AMBIGUOUS)
        from_link = symbolic and not _has(opts, "-r", "--relative")
        no_follow = name == "ln" and _has(opts, "-n", "-h", "--no-dereference")
        into = _values(opts, "-t", "--target-directory")
        if into:
            sources, folders, link = plain, into, None
        elif len(plain) == 1 and name == "ln":
            sources, folders, link = plain, [""], None  # `ln -s /a/b` makes ./b
        elif len(plain) >= 2:
            sources, folders = plain[:-1], plain[-1:]
            # One source: the last operand is the link, or a folder it lands in (unless -T says it isn't one).
            link = plain[-1] if len(plain) == 2 else None
            if _has(opts, "-T", "--no-target-directory"):
                folders = []
        else:
            return []
        for src in sources:
            base = os.path.basename(src.rstrip("/")) or src
            # `ln -sfn a b`: b/a only if b is a real folder; `b/` is followed whatever -n says (BSD ln: R3-3).
            guessed = link is not None and no_follow and not link.endswith(("/", "/."))
            places = [(f"{f.rstrip('/')}/{base}" if f else base, [f, src], not guessed) for f in folders]
            places += [(link, [link], True)] if link is not None else []
            ops.append((src, places, from_link))
    out: list[list[_Made]] = []
    for src, places, from_link in ops:
        wild = [any(_GLOBBY.search(shielded.get(op, op)) for op in spelled_from) for _p, spelled_from, _f in places]
        follows = [follow for _p, _s, follow in places]
        for values in _substitute(_STEP.join([src, *(place for place, _s, _f in places)])):
            target, *links = values.split(_STEP)
            group: list[_Made] = []
            for link_path, is_wild, follow in zip(links, wild, follows, strict=True):
                link_key = _link_key(link_path, cwd)
                spelled = _link_key(link_path, cwd, real=False)
                if from_link and not target.startswith(("/", "~", "$")):
                    to = None if link_key is None else _link_key(target, _folder_of(link_key))
                    group.append((link_key, to, target, spelled, is_wild, follow))
                else:
                    group.append((link_key, _link_key(target, cwd), None, spelled, is_wild, follow))
            out.append(group)
    return out


def _folder_of(key: str) -> str:
    """The folder a placed path is in, as a ``cwd`` for :func:`_link_key` (``""``: the session's folder)."""
    return posixpath.dirname(key).rstrip("/") + "/" if "/" in key else ""


def _link_key(path: str, cwd: str, *, real: bool = True) -> str | None:
    """``path`` placed from the session's folder (``cwd`` as run_escape keeps it), its variables filled in as the
    gate's own judge reads them (``${x:-h}``, ``$TMPDIR``, ``~``), empty and ``.`` parts dropped (``..`` stays:
    through a link it climbs from the target) and, unless ``real`` is False, its longest part already on disk
    resolved. None when the gate can't work it out (a substitution, a variable neither the command nor the run
    sets)."""
    whole = path if path.startswith(("/", "~", "$")) else cwd + path
    place: Callable[[str], str | None] | None = _STATE["place"]
    if place is not None:
        placed = place(whole)
        if placed is None:
            return None
        whole = placed
    else:
        home = (_STATE["home"] or "").rstrip("/")
        for start in ("~", "${HOME}", "$HOME"):
            if home and (whole == start or whole.startswith(start + "/")):
                whole = home + whole[len(start) :]
                break
    parts = [p for p in whole.split("/") if p not in ("", ".")]
    key = ("/" if whole.startswith("/") else "") + "/".join(parts)
    # The session's folder, so `ln -s r s` and a later `tar -C /abs/session/s` name the same link.
    base = (_STATE["session_cwd"] or "").rstrip("/")
    if base.startswith("/") and not key.startswith(("/", "~", "$")):
        key = base + ("/" + key if key else "")
    return _real_prefix(key) if real and key.startswith("/") else key


def _real_prefix(path: str) -> str:
    """``path`` with its longest part already on disk resolved (``/tmp`` is ``/private/tmp``; a symlinked folder is
    its target), the rest as spelled: a link the command makes isn't on disk yet, and ``..`` past it climbs from
    its target, which only the link's record knows."""
    parts = path.split("/")[1:]
    for n in range(len(parts), 0, -1):
        head = "/" + "/".join(parts[:n])
        if os.path.lexists(head):
            real = os.path.realpath(head)
            return "/".join([real.rstrip("/") or "", *parts[n:]]) if parts[n:] else real
    return path


def _name_key(path: str, cwd: str) -> str | None:
    """Like :func:`_link_key`, but the last part kept as spelled: the name itself, not what it points at."""
    stripped = path.rstrip("/")
    head, _, name = stripped.rpartition("/")
    if name in ("", ".", "..") or _UNPLACED.search(name):
        return _link_key(path, cwd)
    folder = _link_key(head + "/" if head else ("/" if stripped.startswith("/") else ""), cwd)
    if folder is None:
        return None
    return f"{folder.rstrip('/')}/{name}" if folder else name


def _worked_out(place: str) -> str | None:
    """``place`` with its ``..`` worked out, when no link this command made lies before the first one (`p/../h`
    with ``p`` a folder the command made is ``h``; through a link, ``l/..`` climbs from the target, which the
    link's own records hold: review of #856, G-a). None when there is none to work out, or one may not be."""
    parts = place.split("/")
    if ".." not in parts:
        return None
    head = [_fold(p) for p in parts[: parts.index("..")]]
    if any(len(link) <= len(head) and head[: len(link)] == link for link in _STATE["made_folds"]):
        return None
    return posixpath.normpath(place)


def _record_made_links(words: list[str], cwd: str, literal: list[str] | None = None) -> None:
    """Keep the links a segment makes, copies or moves, for the writes after it (and, on the second walk, before it),
    and the folders an extract writes below. A link made through or inside a link made earlier is kept where that
    one points too (`ln -s t/a l; ln -s ~ l/k` makes t/a/k: review of #856, B4). More than :data:`MAX_MADE_LINKS`
    links, or :data:`MAX_LINK_RECORDS` records, refuse every write after them, checked before any more work."""
    from scout.kb.hook_paths import TOO_MANY, UNRESOLVED

    made: list[tuple[str, str | None, str | None]] = _STATE["made_links"]
    kept: set[tuple[str, str | None, str | None]] = _STATE["made_set"]
    groups = _made_links(words, cwd, literal)
    if _runs_out_of_order(words):
        _STATE["reorders"] = True
    for i, group in enumerate([*groups, _carried_links(words, cwd)]):
        if _STATE["link_refusal"] is not None:
            break
        if i < len(groups):
            made_ops: set[tuple[tuple[str | None, str | None], ...]] = _STATE["made_ops"]
            made_ops.add(tuple((e[0], e[1]) for e in group))  # each link once, however often it is walked
            if len(made_ops) > MAX_MADE_LINKS:
                _STATE["link_refusal"] = TOO_MANY
                break
        for link, target, relative, spelled, wild, follow in group:
            if link is None or wild:
                _STATE["link_refusal"] = UNRESOLVED  # a link the gate can't place: any write may cross it
                break
            followed = _through_links(link, "", link_itself=True, first_walk=False, literal=True)
            forms, refused = followed if follow else ([], None)
            if refused is not None:
                _STATE["link_refusal"] = refused
                break
            places = [link, *forms]
            places += [w for w in map(_worked_out, places) if w is not None]
            for place in places:
                to = target if relative is None else _link_key(relative, _folder_of(place))
                if (place, to, relative) in kept:
                    continue
                if len(made) >= MAX_LINK_RECORDS:
                    _STATE["link_refusal"] = TOO_MANY
                    break
                made.append((place, to, relative))
                kept.add((place, to, relative))
                _STATE["made_folds"].append(_fold_parts(place))
            if spelled is not None and (link, spelled) not in _STATE["link_spellings"]:
                _STATE["link_spellings"].append((link, spelled))
    for key, spelled in _opaque_trees(words, cwd):
        _add_opaque(key, spelled)


# Programs that run the command they are given later, again, or beside others: an extract in it may run before a write
# that comes first in the text (review of #856, G-c).
_REORDERING = {"xargs", "parallel", "eval", "watch", "nohup", "flock", "chronic"}


def _runs_out_of_order(words: list[str]) -> bool:
    """Whether a segment hands a command to a program that runs it later, again or beside others (`xargs`, `find
    -exec`, `eval`), as its program or a prefix word: anywhere in its words is enough."""
    names = {_program(w) for w in words}
    return bool(names & _REORDERING) or (
        bool(names & {"find", "bfs", "gfind"}) and bool({"-exec", "-execdir", "-ok", "-okdir"} & set(words))
    )


def _add_opaque(key: str, spelled: str | None = None) -> None:
    opaque: list[str] = _STATE["opaque_trees"]
    for one in [key, _worked_out(key)]:
        if one is not None and one not in opaque:
            opaque.append(one)
    if spelled is not None and spelled not in _STATE["opaque_spellings"]:
        _STATE["opaque_spellings"].append(spelled)


def _copy_operands(words: list[str]) -> tuple[str, list[str], str, bool, Any] | None:
    """``(program, sources, destination, into_folder, options)`` of a copy or move that keeps links as links (``cp
    -R|-a|-P|-d``, ``mv``, ``rsync -l|-a``, ``ditto`` without an archive), else None."""
    from scout.kb.other_reads import _LONGS, _VALUES_OF, _getopt, _has, _values

    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS or _program(words[0]) in _PREFIX):
        words = words[1:]
    if not words:
        return None
    name = _GNU_NAMES.get(_program(words[0]), _program(words[0]))
    args = words[1:]
    if name == "mv":
        opts, plain = _getopt(args, _LN_VALUES, _MV_LONGS)
        keeps = True
    elif name in ("cp", "rsync", "ditto"):
        opts, plain = _getopt(args, _VALUES_OF[name], _LONGS[name])
        if name == "cp":
            keeps = _has(opts, "-R", "-r", "-a", "-P", "-d", "--recursive", "--archive", "--no-dereference")
            keeps = keeps and not _has(opts, "-L", "--dereference")
        elif name == "rsync":
            keeps = _has(opts, "-l", "-a", "--links", "--archive") and not _has(opts, "-L", "--copy-links")
        else:
            keeps = not _has(opts, "-x", "-c", "-k")  # an archive's files are _opaque_trees'
    else:
        return None
    if not keeps:
        return None
    into = _values(opts, "-t", "--target-directory") if name in ("cp", "mv") else []
    if into:
        return name, plain, into[-1], True, opts
    if len(plain) < 2:
        return None
    return name, plain[:-1], plain[-1], len(plain) > 2, opts


def _folded(path: str) -> list[str]:
    """:func:`_fold_parts`, remembered for the command (records, unknown folders and sources are folded often)."""
    cache: dict[str, list[str]] = _STATE["fold_cache"]
    if path not in cache:
        cache[path] = _fold_parts(path)
    return cache[path]


def _carried_links(words: list[str], cwd: str) -> list[_Made]:
    """The links a copy or move takes along to its destination: one this command made at or below a source, or one
    already on disk there (security review of #856, B5). A copied symlink keeps its text, so a relative target is
    read from its new folder. A source the command's scan budget can't cover leaves its copy unknown. A loop
    variable in both operands takes one value at a time, and each pair counts against :data:`MAX_LINK_STEPS`
    (review of #856, R3-1)."""
    from scout.kb.hook_paths import TOO_MANY

    operands = _copy_operands(words)
    if operands is None:
        return []
    name, sources, dest, into, _opts = operands
    made: list[tuple[str, str | None, str | None]] = _STATE["made_links"]
    folds: list[list[str]] = _STATE["made_folds"]
    opaque: list[str] = _STATE["opaque_trees"]
    out: list[_Made] = []
    for src in sources:
        for values in _substitute(_STEP.join([dest, src])):
            dest_one, one = values.split(_STEP)
            _STATE["link_steps"] -= 1 + len(made) + len(opaque)
            if _STATE["link_steps"] < 0:
                _STATE["link_refusal"] = TOO_MANY
                return out
            src_key = _name_key(one, cwd)
            if src_key is not None and not made and not opaque and not os.path.lexists(src_key):
                continue  # nothing this command made or extracted, and nothing on disk: nothing to carry
            dest_key = _link_key(dest_one, cwd)
            if src_key is None or dest_key is None:
                if made:  # it may carry a made link somewhere the gate can't see
                    out.append((None, None, None, None, False, True))
                continue
            dir_dest = into or dest_one.endswith("/") or os.path.isdir(dest_key)
            # Where the source lands: the destination itself, or a name inside it (both kept where unsure).
            places = []
            contents = one.endswith(("/", "/.")) or one == "."  # `cp -a s/. d`, `rsync -a s/ d`: s's entries
            if not dir_dest or contents or name == "ditto":
                places.append(dest_key)
            if (dir_dest or name != "ditto") and not one.endswith("/."):
                places.append(f"{dest_key.rstrip('/')}/{posixpath.basename(src_key)}")
            src_parts = _folded(src_key)
            n = len(src_parts)
            # An unknown folder (an extract's) at, below or above the source stays unknown where it lands.
            for tree in list(opaque):
                tree_parts = _folded(tree)
                if tree_parts[:n] == src_parts:
                    rest = tree.split("/")[n:]
                    for p in places:
                        _add_opaque("/".join([p.rstrip("/"), *rest]))
                elif src_parts[: len(tree_parts)] == tree_parts:
                    for p in places:
                        _add_opaque(p)
            for (link, target, relative), folded in zip(list(made), list(folds), strict=True):
                if len(folded) >= n and folded[:n] == src_parts:
                    rest = link.split("/")[n:]
                    out += [("/".join([p.rstrip("/"), *rest]), target, relative, None, False, True) for p in places]
            out += _disk_links(src_key, places)
    return out


def _disk_scan(source: str) -> list[tuple[str, str]] | None:
    """The links on disk at or below ``source``, as ``(path below it, link text)``, read within what is left of the
    command's scan budget (:data:`MAX_SCANNED_ENTRIES` entries read, in all), counted as each entry is read. None
    when the budget runs out first. Remembered per file on disk (device and inode), so a loop, another spelling of
    the same folder (`Big`, `big`) or the second walk doesn't look again (review of #856, R3-2)."""
    import stat

    try:
        info = os.lstat(source)
    except OSError:
        return []
    ident = (info.st_dev, info.st_ino)
    scanned: dict[tuple[int, int], list[tuple[str, str]] | None] = _STATE["scanned"]
    if ident in scanned:
        return scanned[ident]
    if _STATE["scan_left"] <= 0:  # the command's budget is spent: unknown at once, nothing listed
        return None
    found: list[tuple[str, str]] | None = []
    if stat.S_ISLNK(info.st_mode):
        found = [("", os.readlink(source))]
    elif stat.S_ISDIR(info.st_mode):
        stack = [source]
        while stack and found is not None:
            try:
                with os.scandir(stack.pop()) as entries:
                    for entry in entries:
                        _STATE["scan_left"] -= 1
                        if _STATE["scan_left"] < 0:
                            found = None
                            break
                        if entry.is_symlink():
                            found.append((os.path.relpath(entry.path, source), os.readlink(entry.path)))
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
            except OSError:
                continue
    scanned[ident] = found
    return found


def _disk_links(source: str, places: list[str]) -> list[_Made]:
    """The links already on disk at or below ``source``, each placed under every one of ``places``. A source the
    scan budget doesn't cover, or one holding more links than a command may make, leaves its copies unknown
    folders: a later write below one is refused."""
    if not source.startswith("/"):
        return []
    found = _disk_scan(source)
    if found is None or len(found) > MAX_MADE_LINKS:
        for place in places:
            _add_opaque(place)
        return []
    out: list[_Made] = []
    for below, text in found:
        for place in places:
            link = f"{place.rstrip('/')}/{below}" if below else place
            if text.startswith("/"):
                out.append((link, _link_key(text, ""), None, None, False, True))
            else:
                out.append((link, None, text, None, False, True))  # read from its new folder by _record_made_links
    return out


def _opaque_trees(words: list[str], cwd: str) -> list[tuple[str, str | None]]:
    """The folders an extract (or a copy from another host) writes below, placed and as spelled: what lands there,
    links included, can't be known, so a later write below one in the same command is refused (security review of
    #856, B5)."""
    from scout.kb.other_reads import COPY_PROGRAMS, EVERYWHERE, _has, copy_writes

    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS or _program(words[0]) in _PREFIX):
        words = words[1:]
    if not words:
        return []
    name = _GNU_NAMES.get(_program(words[0]), _program(words[0]))
    if name == "hdiutil" and "attach" in words[1:]:  # a disk image mounted at a folder: its files are unknown too
        points = [b for a, b in zip(words, words[1:], strict=False) if a == "-mountpoint"]
        return [(key, _link_key(one, cwd, real=False)) for one in points if (key := _link_key(one, cwd)) is not None]
    program = COPY_PROGRAMS.get(name)
    if program is None:
        return []
    archive = program.kind in _OPAQUE_KINDS
    if program.kind == "ditto":
        operands = _copy_operands(words)
        archive = operands is None or _has(operands[4], "-x", "-k")
    elif name == "rsync":  # from another host (`host:x`, `user@host:x`, `rsync://`): what it brings, links too, is
        # unknown (review of #856, round 4). scp -r copies what links point to, so it isn't one.
        from scout.kb.other_reads import _LONGS, _VALUES_OF, _getopt, _remote

        _opts, plain = _getopt(words[1:], _VALUES_OF[name], _LONGS[name])
        archive = any(_remote(one) != one for one in plain[:-1])
    if not archive:
        return []
    copied = copy_writes(name, words[1:])
    out = []
    for tree in [] if copied is None else copied.trees:
        for one in [] if tree == EVERYWHERE else _substitute(tree):
            key = _link_key(one, cwd)
            if key is not None:
                out.append((key, _link_key(one, cwd, real=False)))
    return out


def _crossed_link(key: str) -> str | None:
    """The longest link this command made that ``key`` starts with (case-folded parts), or None."""
    folded = _folded(key)
    best: tuple[int, str] | None = None
    for (link, _target, _relative), parts in zip(_STATE["made_links"], _STATE["made_folds"], strict=True):
        if len(parts) <= len(folded) and folded[: len(parts)] == parts and (best is None or len(parts) > best[0]):
            best = (len(parts), link)
    return None if best is None else best[1]


def _may_cross(key: str, *, first_walk: bool = True, skip: str | None = None) -> bool:
    """Whether a path the shell still fills in or matches (``s/h*``, ``/t?p/x``) may name a made link, or a place
    below a folder an extract wrote: its spelled start leads to one, resolved or as the command spelled it, with
    or without the ``/private`` macOS puts before ``/tmp`` and ``/var``. ``skip``: a link whose literal name the
    path crosses (`"h*"` quoted), so only the other links count: the shell's glob may still match one of them."""
    m = _UNPLACED.search(key)
    head = _fold(key if m is None else key[: m.start()])
    heads = {head, head[len("/private") :] if head.startswith("/private/") else "/private" + head}
    skipped = None if skip is None else _folded(skip)
    places = [link for link, _target, _relative in _STATE["made_links"]] + _STATE["opaque_trees"]
    places += [spelled for _link, spelled in _STATE["link_spellings"]] + _STATE["opaque_spellings"]
    places += _STATE["opaque_first"] if first_walk else []
    spelled_of = {spelled: link for link, spelled in _STATE["link_spellings"]}
    for one in places:
        if skipped is not None:
            parts = _folded(spelled_of.get(one, one))
            if parts[: len(skipped)] == skipped:
                continue
        folded = "/".join(_folded(one))
        for start in heads:
            if folded.startswith(start) or start.startswith(folded + "/") or start == folded:
                return True
    return False


def _through_links(
    path: str,
    cwd: str,
    *,
    link_itself: bool = False,
    own: frozenset[tuple[str, str | None]] = frozenset(),
    first_walk: bool = True,
    literal: bool = False,
) -> tuple[list[str], str | None]:
    """Where a write of ``path`` lands through the links this command makes, copies or moves: each place a link it
    crosses points to, chains followed to the end, matched case-folded (round-2 security review of #842; review of
    #856). Placed from the session's folder; empty when it crosses none. Matched on the spelling with and without
    its ``..`` worked out, since through a link ``s/..`` is the target's parent, not ``s``'s. The second item is a
    refusal: more than :data:`MAX_LINK_FORMS` places (TOO_MANY), a link or path the gate can't place (UNRESOLVED),
    or a place below a folder an extract wrote (:data:`scout.kb.hook_paths.UNPACKED`). ``link_itself``: the path
    names the link, not what it holds (``rm s``, ``mv s t``, the link ``ln -sf x s`` replaces), so a link it names
    exactly isn't followed. ``own``: the links the judged segment makes itself, which it can't write through (`ln
    -s r/.git g` doesn't write g/.git). ``first_walk``: the folders the first walk saw extracts write count too, for
    a command that runs part of itself again (a loop's next pass extracts before this write). ``literal``: the
    path's characters are all literal (a link name read from its quoted word, or from the disk)."""
    from scout.kb.hook_paths import TOO_MANY, UNPACKED, UNRESOLVED

    made: list[tuple[str, str | None, str | None]] = _STATE["made_links"]
    opaque: list[str] = _STATE["opaque_trees"] + (_STATE["opaque_first"] if first_walk else [])
    if not made and not opaque and _STATE["link_refusal"] is None:
        return [], None
    if _STATE["link_refusal"] is not None:
        return [], _STATE["link_refusal"]
    keep = link_itself and not path.endswith("/")  # `rm s/` goes through the link
    starts: list[str] = []
    for one in _substitute(path):  # each value the command's own variables give it (`ln -s r $d && tar -C $d`)
        _STATE["link_steps"] -= 1
        if _STATE["link_steps"] < 0:
            return [], TOO_MANY
        key = _link_key(one, cwd)
        if key is None:
            return [], UNRESOLVED
        if not literal and _UNPLACED.search(key):
            # A link's own name was read literal (`ln -s a "b (copy)"`): a pattern only in it isn't one, but the
            # shell's glob on the same spelling may still match another made link (`"h*"` and `hz`).
            parts = key.split("/")
            named = next(i for i, part in enumerate(parts) if _UNPLACED.search(part)) + 1  # through the first one
            crossed = _crossed_link(key)
            crossed_len = len(_folded(crossed)) if crossed is not None else 0
            in_name_only = crossed_len >= named and not _UNPLACED.search("/".join(parts[crossed_len:]))
            skip = "/".join(parts[:named]) if in_name_only else None  # that name, and every link under it
            if _may_cross(key, first_walk=first_walk, skip=skip):
                return [], UNRESOLVED
            if not in_name_only:
                continue
        starts += [key, posixpath.normpath(key)] if key else [key]
    links = [
        (folded, target)
        for (link, target, _relative), folded in zip(made, _STATE["made_folds"], strict=True)
        if (link, target) not in own
    ]
    below = [(tree, _fold_parts(tree)) for tree in opaque]
    todo = list(dict.fromkeys(starts))
    seen = {_fold(one) for one in todo}
    out: list[str] = []
    while todo:
        nxt = []
        for one in todo:
            _STATE["link_steps"] -= len(links) + len(below)
            if _STATE["link_steps"] < 0:
                return out, TOO_MANY
            parts = one.split("/")
            folded = [_fold(p) for p in parts]
            # Below an extract's folder: a link or removal doesn't follow its last part, so its folder is what counts.
            inside = folded[:-1] if keep else folded
            for tree, tree_parts in below:
                if len(inside) > len(tree_parts) and inside[: len(tree_parts)] == tree_parts:
                    return out, f"{UNPACKED} ({tree})"
            for link_parts, target in links:
                n = len(link_parts)
                if len(parts) < n or folded[:n] != link_parts or (keep and len(parts) == n):
                    continue
                if target is None:
                    return out, UNRESOLVED
                landed = "/".join([target.rstrip("/"), *parts[n:]]) if parts[n:] else target
                for form in (landed, posixpath.normpath(landed)):
                    if _fold(form) in seen:
                        continue
                    seen.add(_fold(form))
                    out.append(form)
                    nxt.append(form)
                    if len(out) > MAX_LINK_FORMS:
                        return out, TOO_MANY
        todo = nxt
    return out, None


def _hook_write_form(
    words: list[str], targets: list[str], cwd: str, fed: str | None = None, *, guess: bool = False
) -> str | None:
    """Whether a command writes what decides which checks run: a redirect (``targets``, where the shell runs), or
    a command that writes files, judged past the programs that run it (:func:`_run_commands`: ``env -C ~ cp x
    .zshrc``, ``timeout 5 tar -x -C .git/hooks``, ``find … -exec cp …``; ``fed``, the segment piped into this one,
    is what ``xargs`` gives its command). ``guess``: the program is one an unknown command word may be
    (_unknown_reader_escape), so an option it doesn't have doesn't fail closed."""
    found = _command_write_form([], targets, cwd) if targets else None
    for command, files, folder in [] if found else _run_commands(words, cwd, fed):
        found = _command_write_form(command, files, folder, guess=guess)
        if found is not None:
            break
    return found


def _moved_sources(args: list[str], name: str = "mv") -> list[str]:
    """The sources a ``mv`` (or an ``rsync --remove-source-files``) takes away: every operand but the destination,
    which is ``-t DIR``'s DIR when there is one (xargs puts what it reads after it: ``xargs mv -t DIR``)."""
    from scout.kb.other_reads import _VALUES_OF, COPY_PROGRAMS

    program = COPY_PROGRAMS.get(name)
    takes = _VALUES_OF.get(program.kind, set()) if program is not None else {"-S", "--suffix"}
    target: int | None = None
    values: set[int] = set()
    for k, a in enumerate(args):
        if name == "mv" and a in ("-t", "--target-directory"):
            target = k + 1
        elif a in takes:
            values.add(k + 1)
    plain = [k for k, a in enumerate(args) if (not a.startswith("-") or a == "-") and k not in values]
    if name == "mv" and any(a.startswith(("--target-directory=", "-t")) and len(a) > 2 for a in args):
        return [args[k] for k in plain if k != target]  # `-tDIR`, `--target-directory=DIR`: every operand
    if target is not None:
        return [args[k] for k in plain if k != target]
    return [args[k] for k in plain[:-1]]


def _unseen_sources(name: str, args: list[str]) -> list[str]:
    """``args`` of a copy, each source that holds an operand xargs or parallel gives it from input the gate can't
    read (UNSEEN_INPUT) as _BELOW: only its name lands in the destination, so that is a folder written below
    (``ls notes | xargs -I{} cp notes/{} /tmp/n/``). A destination made from it stays unresolved."""
    if name not in ("cp", "mv", "install", "rsync", "scp", "ditto") or not any(UNSEEN_INPUT in a for a in args):
        return args
    from scout.kb.other_reads import _VALUES_OF, COPY_PROGRAMS

    program = COPY_PROGRAMS.get(name)
    takes = _VALUES_OF.get(program.kind, set()) if program is not None else {"-t", "--target-directory", "-S"}
    target = name in ("cp", "mv", "install") and any(
        a in ("-t", "--target-directory") or a.startswith(("--target-directory=", "-t")) for a in args
    )  # rsync's -t is --times
    # An option's value is no operand: `-t DIR`'s DIR is the destination, unresolved when made from input.
    values = {k + 1 for k, a in enumerate(args) if a in takes}
    plain = [k for k, a in enumerate(args) if not a.startswith("-") and k not in values]
    dest = None if target else (plain[-1] if plain else None)
    return [_BELOW if UNSEEN_INPUT in a and k in plain and k != dest else a for k, a in enumerate(args)]


def _command_write_form(words: list[str], targets: list[str], cwd: str, *, guess: bool = False) -> str | None:
    """Whether the command ``words`` (its program first), run in ``cwd``, or a write of ``targets`` writes what
    decides which checks run. A copy or extract program writes where :func:`scout.kb.other_reads.copy_writes`
    says: files; folders it may write anywhere below (an extract's, ditto's target), judged as :data:`TREE` (one
    that is, holds or is inside a protected path or a repository's git dir is a protected write); and split's
    prefixes, as :data:`PREFIX`."""
    from scout.kb import hook_paths
    from scout.kb.other_reads import EVERYWHERE, backup_writes, copy_writes, ssh_writes

    written = list(targets)
    removed: list[str] = []
    linked: list[str] = []
    inside_only: list[str] = []  # ln -n's place inside a real folder
    stored: list[str] = []  # a symlink's target operands: judged as spelled only
    trees: list[str] = []
    prefixes: list[str] = []
    copied_files: list[str] = []
    if words:
        name, args = _program(words[0]), words[1:]
        name = _GNU_NAMES.get(name, name)
        plain = [a for a in args if not a.startswith("-")]
        if name in _REMOVERS:
            removed += _moved_sources(args) if name == "mv" else plain
        if name == "rsync" and any(a in ("--remove-source-files", "--remove-sent-files") for a in args):
            # Each source file it sends goes: from a folder, every file below it (a repository's .git/config and
            # hooks too, whatever it --excludes: review of #855, round 3).
            sources = _moved_sources(args, "rsync")
            removed += sources
            written += [f"{source.rstrip('/')}/{_BELOW}" for source in sources]  # judged as a folder written below
        args = _unseen_sources(name, args)
        copied = copy_writes(name, args, guess=guess)
        if copied is not None:
            written += copied.files
            copied_files += copied.files
            trees += copied.trees
            prefixes += copied.stems
        # cp, install and rsync write where copy_writes says, read with their own options (`--exclude .git` names
        # no source: review of #842, round 5).
        if name == "mv":
            written += _destinations(name, args)
        if name in ("mv", "ln"):  # GNU's -b/--suffix renames each file it replaces
            backups = backup_writes(name, args)
            written += backups.files
            trees += backups.trees
        if name == "ln":
            from scout.kb.other_reads import AMBIGUOUS, _getopt, _has, _values

            linked += plain  # the link and what it points at: either may be a protected file
            # A symlink only holds its target's text: what the target crosses is written only by a hard link.
            if _has(_getopt(args, _LN_VALUES, _LN_LONGS)[0], "-s", "--symbolic", AMBIGUOUS):
                stored = plain[:-1] if len(plain) >= 2 else plain
            if len(plain) >= 2:  # a symlink's relative target is read from the link's own folder
                link_dir = os.path.dirname(plain[-1].rstrip("/")) or "."
                linked += [f"{link_dir}/{src}" for src in plain[:-1] if not src.startswith(("/", "~"))]
                # Into a folder, or a link to one, the link is made inside it (`ln -sf x h` with h a folder writes
                # h/x: review of #856). With -n (BSD -h) a link to a folder is replaced, not followed, so only a
                # real folder takes it: that place is judged, but not through the links the command made.
                ln_opts, ln_plain = _getopt(args, _LN_VALUES, _LN_LONGS)
                into = _values(ln_opts, "-t", "--target-directory")
                if into:
                    folder, sources = into[-1], ln_plain
                else:
                    folder, sources = (ln_plain[-1] if ln_plain else ""), ln_plain[:-1]
                inside = [f"{folder.rstrip('/')}/{os.path.basename(src.rstrip('/'))}" for src in sources]
                no_follow = not folder.endswith(("/", "/.")) and (
                    "--no-dereference" in args
                    or any(a.startswith("-") and not a.startswith("--") and ("n" in a or "h" in a) for a in args)
                )
                (inside_only if no_follow else linked).extend(inside)
        if name == "sed" and any(_SED_IN_PLACE.match(a) for a in args):
            written += _edited_files(args, "ef")
        elif name == "perl" and any(a.startswith("-") and "i" in a for a in args):
            written += _edited_files(args, "eE")
        elif name in _WRITERS:
            written += args
        elif name in _COPIERS and copied is None:  # ln
            written += args[-1:]
        elif name == "dd":
            written += [a[3:] for a in args if a.startswith("of=")]
        elif name == "parsort":  # sort's -o, --output
            written += [v for f, v in zip(args, args[1:], strict=False) if f in ("-o", "--output")]
            written += [a[2:] for a in args if a.startswith("-o") and len(a) > 2]  # `-oFILE`
            written += [a.split("=", 1)[1] for a in args if a.startswith("--output=")]
        elif name in ("curl", "wget"):
            for flag, value in zip(args, args[1:], strict=False):
                if flag in ("-o", "--output", "-O", "--output-document"):
                    written.append(value)
        written += ssh_writes(name, args)  # ssh's -E log, its -o UserKnownHostsFile
    # A path that crosses a link this command makes, copies or moves is judged where the link points too, placed from
    # the session's folder (round-2 security review of #842: `ln -s repo s && tar -C s`; review of #856). A removal,
    # or the link ln replaces, names the link itself: a link it names exactly isn't followed (`rm s`).
    made = ((False, written), (True, removed), (TREE, trees), (PREFIX, prefixes), ("ln", linked), ("cp", copied_files))
    through: dict[object, list[str]] = {}
    own = frozenset((e[0], e[1]) for group in _made_links(words, cwd) for e in group if e[0] is not None)
    # A remover's operands are removals, not writes (`tar -C out && rm out/a.tgz`: review of #856), and ln's are
    # the link it makes (judged as one, below), not a write through it.
    removing = set(removed) | set(linked)
    for kind, paths in made:
        through[kind] = []
        for path in dict.fromkeys(paths):
            if (kind is False and path in removing) or (kind == "ln" and path in stored):
                continue
            forms, refused = _through_links(
                path, cwd, link_itself=kind is True or kind == "ln", own=own, first_walk=kind != "ln"
            )
            if refused is not None and _PROTECT is not None:
                return refused
            through[kind] += forms
    if _PROTECT is not None:
        if EVERYWHERE in trees:  # say so, rather than name the first protected path below `/`
            return hook_paths.ANYWHERE
        # A removed path, or a folder written below, is checked once, the stricter way.
        gone = list(dict.fromkeys(removed))
        below = list(dict.fromkeys(t for t in trees if t not in gone))
        written_only = list(dict.fromkeys(p for p in written if p not in gone and p not in below and p not in linked))
        kinds: tuple[tuple[list[str], WriteKind, str], ...] = (
            (written_only, False, cwd), (linked, False, cwd), (inside_only, False, cwd), (gone, True, cwd),
            (below, TREE, cwd), (prefixes, PREFIX, cwd), (through[False], False, ""), (through["ln"], False, ""),
            (through[True], True, ""), (through[TREE], TREE, ""), (through[PREFIX], PREFIX, ""),
        )  # fmt: skip
        for paths, write_kind, at in kinds:
            for path in paths:
                # A find's `{}` (each match), or a path below a lister's folder, is asked about as what it stands for;
                # `$PWD` as the folder the command runs in (an -execdir command's: review of #855, round 3).
                found = _check(*_found_kind(_put_pwd(path, at), write_kind, at))
                if found is not None:
                    return found
    # Without a gate's rules: an extract into or below a .git folder, or split's names there, by their spelling.
    places = [(p, cwd) for p in [*trees, *prefixes, *copied_files]] + [
        (p, "") for p in [*through[TREE], *through[PREFIX], *through["cp"]]
    ]
    for path, at in places:
        if _IN_GIT_DIR.search(path if path.startswith("/") else at + path):
            return ".git/hooks"
    spelled_writes = [(p, cwd) for p in [*written, *inside_only]] + [(p, "") for p in [*through[False], *through["ln"]]]
    for path, at in spelled_writes:
        m = _HOOK_FILE.search(path if path.startswith("/") else at + path)
        if m is not None:
            return ".git/config" if m[1] == "config" else ".git/hooks"
        if _AGENT_SETTINGS_FILE.search(path):
            return "agent settings"  # scout.kb.hook_paths.AGENT_SETTINGS
        if _USER_GIT_CONFIG_FILE.search(path):
            return "git config"  # scout.kb.hook_paths.USER_GIT_CONFIG
    return None


def expansion_escape(command: str) -> str | None:
    """The form of a parameter expansion in ``command`` that assigns a name that matters (HOME, XDG_CONFIG_HOME, the
    run's own variables) or one built at run time: ``${HOME:=…}``, ``${HOME::=…}``, ``${(P)v::=…}``. Read on the
    whole text, since the parser splits segments at ``(``, and a nested ``sh -c`` or ``eval`` is a substring of it."""
    from scout.kb import raw_read

    command = raw_read.join_continuations(command)  # `${HO\<NL>ME:=x}` is `${HOME:=x}`
    fd = _NAMED_FD.search(command)
    if fd is not None:
        return _name_form(fd[1])
    m = _PARAM_ASSIGN.search(command)
    if m is None:
        return None
    return _name_form(m[1]) if m[1] else HOME_FORM


def even_dollar_escape(command: str) -> str | None:
    """HOME_FORM when ``command`` has an even run of ``$`` before a quote that holds a backslash (``eval $$'; \\x72ead
    HOME'``): bash reads ``$$`` and a plain quote, zsh a ``$`` and then ``$'…'``, and :func:`_ansi_c` keeps bash's
    reading, so the command zsh runs may set HOME unread. The gate asks it last, after :func:`run_escape`, whose own
    reasons (a KB read, a background, either reading) say more. No scheduled run in the replay has one."""
    from scout.kb import raw_read

    joined = raw_read.join_continuations(command)
    return HOME_FORM if _EVEN_DOLLAR_QUOTE.search(command) or _EVEN_DOLLAR_QUOTE.search(joined) else None


def _name_form(name: str) -> str | None:
    """The form a run's change to the variable ``name`` takes, or None when it may change it."""
    if name in RUN_VARS:
        return "env"
    if name == "HOME":
        return HOME_FORM
    if name == "XDG_CONFIG_HOME":
        return XDG_CONFIG_FORM
    # GIT_CONFIG_GLOBAL and the rest: unset, unexported or read into, git may read another file's hooksPath.
    return GIT_CONFIG_FORM if _GIT_CONFIG_NAME.fullmatch(name) else None


def _target_form(word: str, *, assigns: bool, value_matters: bool = True) -> str | None:
    """The form of setting the target ``word`` (``NAME``, ``NAME=value``, ``NAME+=value``, ``NAME[sub]=value``):
    HOME_FORM for a name the parser can't read for certain, the name's own form for one that matters, else None.
    ``assigns``: a bare ``NAME`` sets it too (``read NAME``, ``local NAME``), not only ``NAME=…``."""
    name, op, _ = re.match(r"([^=+]*(?:\+(?!=)[^=+]*)*)(\+?=)?(.*)", word, re.S).groups()  # type: ignore[union-attr]
    if not _PLAIN_NAME.fullmatch(name):
        return HOME_FORM
    form = _name_form(name)
    if form is None or (op is None and not assigns):
        return None
    if form == HOME_FORM and value_matters and op is not None and not _sets_home(word):
        return None  # `HOME=$HOME`, `HOME=~`, `HOME+=`: HOME stays as it is
    return form


def _name_escape(words: list[str]) -> str | None:
    """The form of this command's change to a variable that matters, or to one it names at run time (which may be
    HOME): HOME_FORM, XDG_CONFIG_FORM or "env". It reads the command's own assignments (``HOME=x cmd``, ``HOME+=…``,
    ``HOME[1]=…``, and ``$v=…`` or ``H$v=…`` as a command word, which ``eval`` makes an assignment), an earlier
    segment's the parser recorded (``HOME=x; …``), an arithmetic assignment (``(( HOME = 0 ))``, ``let``), and the
    targets of the builtins that set or unset what they name: ``export``/``typeset``/… (``export HOME`` alone
    changes nothing), ``unset``, ``read``, ``mapfile``, ``vared``, ``getopts``, ``printf -v``, ``for``/``select``.
    A target is denied when it isn't a plain name (``$v``, ``H$v``, ``HOM?``): the parser can't rule out HOME.
    An expansion that assigns is :func:`expansion_escape`'s."""
    recorded = _STATE["vars"].get("HOME")
    if recorded is not None and recorded not in ([v] for v in _SAME_HOME):
        return HOME_FORM
    i = 0
    while i < len(words) and (
        _ASSIGN_ANY.match(words[i]) or words[i] in _KEYWORDS or words[i] in _PREFIX or words[i] == "repeat"
    ):
        if words[i] == "repeat":
            i += 1  # zsh's `repeat N cmd`: skip the count too
        elif _ASSIGN_ANY.match(words[i]):
            form = _target_form(re.sub(r"\[[^\]]*\]", "", words[i], count=1), assigns=False)
            if form is not None:
                return form
        i += 1
    if i == len(words):
        return None
    head, args = words[i], words[i + 1 :]
    if _BUILT_HEAD.match(head):
        return HOME_FORM  # `$v=…`, `H${v}=…`: `eval` makes it an assignment to a name built at run time
    if args and args[0] in _ARITH_OPS:
        return _target_form(f"{head}=x", assigns=False, value_matters=False)  # `(( HOME = 0 ))`
    name = _basename(head)
    if name not in _NAMERS:
        return None
    if name in _STRICT_SETTERS:
        for arg in args:
            if _PROTECTED_WORD.search(arg) or (not arg.startswith("-") and _BUILDS_A_NAME.search(arg)):
                return HOME_FORM
        return None
    if name == "let":
        for arg in args:
            for m in _ARITH_ASSIGN.finditer(arg):
                form = _target_form(f"{m[1]}=x", assigns=False, value_matters=False)
                if form is not None:
                    return form
        return None
    if name in ("print", "printf"):
        for arg in args:
            if arg == "--" or not arg.startswith("-") or len(arg) == 1:
                break
            if "$" in arg or "`" in arg:
                return HOME_FORM  # `print -$x NAME`: the option may be -v, and `-vHOME` names its target itself
    targets = _targets(name, args)
    options = [a for a in args if a.startswith(("-", "+")) and a not in ("-", "--")]
    for target in targets:
        if name == "export" and not options and _PLAIN_NAME.fullmatch(target):
            continue  # `export HOME`, `export SCOUT_MODE`: the value stays as it is
        form = _target_form(target, assigns=True)
        if form is not None:
            return form
        if name in _DECLARERS and "-n" in options and "=" in target:
            form = _name_form(target.split("=", 1)[1])  # `declare -n ref=HOME`: every later `ref=…` sets HOME
            if form is not None:
                return form
    return None


def _targets(name: str, args: list[str]) -> list[str]:
    """The words ``name``'s builtin sets or unsets, among ``args``: not its options, and not their values."""
    if name in ("for", "select"):
        return args[:1]
    if name == "getopts":
        return (args[1:] if args[:1] == ["--"] else args)[1:2]
    if name == "set":  # zsh's `set -A NAME …`, `set +A NAME …`: the array it names (round 3 of #879)
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-", "--") or not a.startswith(("-", "+")):
                break
            if "A" in a[1:]:
                return args[i + 1 : i + 2]
            i += 2 if a[1:].endswith("o") else 1  # `-o noglob`: an option's name, not an array (round 4)
        return []
    if name in ("printf", "print"):
        for i, a in enumerate(args):
            if a == "--" or not a.startswith("-") or len(a) == 1:
                break
            if "v" in a[1:]:  # `-v NAME`, zsh's `-rv NAME`, `-vNAME`
                rest = a[a.index("v", 1) + 1 :]
                return [rest] if rest else args[i + 1 : i + 2]
        return []
    if name == "zstyle":
        if args[:1] in (["-s"], ["-a"], ["-b"]):
            return args[3:4]
        return args[1:2] if args[:1] == ["-g"] else []
    if name == "zformat":
        return args[1:2] if args[:1] in (["-f"], ["-a"]) else []
    if name == "strftime":
        return args[1:2] if args[:1] and args[0].startswith("-") and "s" in args[0] else []
    takes = _NAMER_VALUE_OPTIONS.get(name, "")
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith(("-", "+")) and len(a) > 1 and a != "--" and not out:
            letters = a[1:]
            first = next((k for k, c in enumerate(letters) if c in takes), None)
            if first is not None and first == len(letters) - 1:
                i += 1  # its value is the next word: `-t $T`, `-p "$prompt"`, `-d ''`
            elif (
                name in _DECLARERS and letters[-1] in _NUMBER_OPTIONS and args[i + 1 : i + 2] and args[i + 1].isdigit()
            ):  # noqa: E501
                i += 1  # `typeset -i 10 x`: a base or width
            i += 1
            continue
        if a != "--":
            out.append(a)
        i += 1
    return out


# ----- a command word the shell builds as the command runs ---------------------------------------------------
#
# Every rule above knows a program by the text of its command word, so a word the shell only fills in as the command
# runs (`c=re; c+=ad; $c HOM? <<< h`, `$(echo daer | rev) HOME`, `rea? HOME` once a file named `read` exists,
# `${(L)c} …`, `f(){ "$@"; }; f $c …`) escaped all of them. Such a word is now judged by what it becomes:
#
# - `NAME=<plain word>` set once earlier in the same command, used as `$NAME`, `"$NAME"` or `${NAME}`, is that word
#   (a value of `$HOME`, `$PWD` or `~` and plain text too, and a `for` loop over plain words is each of them); a
#   function's call is its body with the call's arguments put in, whatever the body does with them.
# - Denied always (COMMAND_WORD_FORM): a glob or brace list, a command substitution or backtick, a zsh flag or
#   modifier and every other `${…}` form, a variable assigned more than once, with `+=`, by `read`/`typeset -l`/… or
#   to a glob, and one the command never assigns (the environment's, or `$1` outside a function). None of these was
#   a scheduled run's command word in 288 runs (2026-08-05 to 11-24) but one `$( … ) $f`.
# - Behind DENY_UNRESOLVED_COMMAND_WORDS (the gate's switch; allowed and recorded until there is data): a `for` loop
#   over words that aren't plain (COMMAND_WORD_KINDS: LOOP_WORD), a variable assigned a substitution or other
#   variables (ASSIGNED_WORD, `scripts/$f` included), and `$@`/`$1` as a function body's command word
#   (WRAPPER_WORD).

COMMAND_WORD_FORM = "a command word built at run time"
LOOP_WORD = "loop_variable"
ASSIGNED_WORD = "assigned_expansion"
WRAPPER_WORD = "wrapper_function"
# After `.`, `source` or `autoload`: a variable set before it, or a program that may now be a function the file
# defined. Judged as it reads, and recorded (or, with the switch on, denied).
SOURCED_WORD = "sourced_function"
COMMAND_WORD_KINDS = (LOOP_WORD, ASSIGNED_WORD, WRAPPER_WORD, SOURCED_WORD)
# Each segment of the last run_escape whose command word the gate filled in, as it then reads (`x=grep; $x -r a .`
# is `grep -r a .`), for the gate's text check (scout.kb.raw_read), which reads programs by name too.
RESOLVED: list[str] = []
# The vault's own scripts (git tracks them, unchanged from HEAD: scout.kb.script_files) whose text read the KB, or
# ran a script the gate couldn't read, in the last run_escape: recorded, not denied (VAULT_SCRIPT_READ).
RECORDED_SCRIPTS: set[str] = set()
# What a kept verdict (scout.kb.script_verdicts) recorded, replayed in the last run_escape: the gate's categories and
# the number of tracked scripts' KB reads.
CACHED_CATEGORIES: set[str] = set()
CACHED_TRACKED: list[int] = [0]
# Set while the owner's upgrade works out a kept verdict (scout.kb.script_verdicts._walk): the script walked (its
# positional parameters left unfilled), and what the walk read: every script file, and the environment names their
# texts name.
CACHE_BUILD: dict[str, Any] | None = None
# KB reads in the text of a vault script git tracks unchanged (the vault's own or run-written) in the last run_escape:
# recorded as kb_read:tracked_script, not denied, while DENY_TRACKED_SCRIPT_KB_READS is off (Jordan, after the sixth
# replay of #840: the runs' tooling reads the KB with cat and grep, the #453 debt; `scoutctl kb` replaces it, and then
# the switch goes on). Scripts of any other kind, and the run's own commands, are denied as ever.
RECORDED_KB_READS: set[str] = set()
DENY_TRACKED_SCRIPT_KB_READS = False
# Vault scripts git tracks unchanged that run after a program the gate can't follow (an interpreter running a file,
# an archive, a git checkout) that wasn't handed their path or a folder above it: recorded, as
# program_path:rewritable_script; that program could still rewrite them first (the coordinator, sixth replay).
RECORDED_REWRITABLE: set[str] = set()
# Which RESOLVED texts are a script's text, by index, with what the script is: a deny from the gate's text check of
# one says so (scout.hooks.kb_read_gate).
RESOLVED_WHY: dict[int, tuple[str, str, str]] = {}  # index -> (what the script is, its mode, its path)
# The scripts a Scout run last committed whose text did what the gate can't follow, in the last run_escape: recorded
# under their own category (program_path:run_written_script), never with the vault's own.
RECORDED_RUN_SCRIPTS: set[str] = set()
# Why the script a deny came from in the last run_escape is judged in full (script_files.vault_class: outside the
# vault, untracked, edited, last committed by a run, written by this command), for the deny's first line.
DENIED_IN: list[str] = []
# Set by run_escape: what a run's gate makes of a COMMAND_WORD_KINDS word (a form to deny it, or None to let it be).
_COMMAND_WORD: Callable[[str], str | None] | None = None
# What a COMMAND_WORD_KINDS word let be stands for: a program that may read every operand, recursively, and set a
# variable it names (see _unknown_reader_escape). No real word is spelled so.
_UNKNOWN_READER = "\ue010"
# What `$(mktemp …)` prints, ahead of its template: a folder the command made. No real path is spelled so.
MKTEMP_MARK = "\ue011"
# What `$HOME` and `$PWD` stand for in a command word: only its last part names the program.
_PLACES = {"HOME": "/__scout_home__", "PWD": "/__scout_pwd__"}
# A reference in a word: `${…}` (1), `$NAME` (2), `$` and one more character (3), or a lone `$` at the end.
_WORD_REF = re.compile(r"\$(?:\{([^{}]*)\}|([A-Za-z_][A-Za-z0-9_]*)|(.)|$)", re.S)
_GLOB_CHARS = re.compile(r"[*?\[]")
_BRACE_LIST = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
# Programs that run the next word as a program, and the options whose value is the next word.
# (shell_prefixes: the modifiers and launchers both gates share, and env/nohup, judged on their own besides).
_RUNS_NEXT = _PREFIX | shell_prefixes.LAUNCHERS | {
    "env", "nohup", "ionice", "chronic", "setsid", "doas", "taskpolicy", "chrt", "flock", "watch", "lockf",
    "niceload",
}  # fmt: skip
# Read getopt-style (`-uroot`, `-n 5`, `-o0`): the first of these letters in a bundle takes the rest, else the
# next word. GNU time's `-o FILE` is a file it writes (_run_commands).
_RUNNER_VALUE_OPTIONS = {
    "sudo": "ugChpUrtDT", "nice": "n", "exec": "a", "xargs": "ILnPsdEJRSa", "env": "uCSPa", "timeout": "sk",
    "gtimeout": "sk", "stdbuf": "ioe", "gstdbuf": "ioe", "ionice": "cnp", "xcrun": "", "arch": "",
    "sandbox-exec": "fnpD", "caffeinate": "tw", "parallel": "jnNIaSCdELsP", "time": "of", "doas": "uC",
    "taskpolicy": "cdgtlp", "chrt": "TPD", "flock": "wEc", "watch": "n", "lockf": "t", "niceload": "nlLmtsp",
}  # fmt: skip
# Letters whose value, optional, is only ever the rest of their word (GNU xargs' `-i[R]`, `-e[EOF]`, `-l[N]`).
_RUNNER_OPTIONAL_VALUES = {"xargs": "iel", "parallel": "i"}
# Words a runner takes after its options, before the command: timeout's duration, chrt's priority, flock's and
# lockf's file.
_RUNNER_POSITIONALS = {"timeout": 1, "gtimeout": 1, "chrt": 1, "flock": 1, "lockf": 1}


def _longs(takes: str, optional: str = "", flags: str = "") -> dict[str, str]:
    """A runner's long options (``--name``), each ``"value"`` (takes the next word unless given with ``=``),
    ``"optional"`` (a value only with ``=``) or ``"flag"``."""
    table = {f"--{n}": "value" for n in takes.split()}
    table |= {f"--{n}": "optional" for n in optional.split()}
    return table | {f"--{n}": "flag" for n in (flags + " help version").split()}


# GNU's runners' long options, which getopt_long takes by any unique prefix (`timeout --sig KILL`, `genv
# --chd=DIR`): an unknown or ambiguous one fails closed, since the gate can't say which word is the command.
_RUNNER_LONGS: dict[str, dict[str, str]] = {
    "env": _longs("unset chdir split-string argv0", "block-signal default-signal ignore-signal",
                  "ignore-environment null list-signal-handling debug"),
    "timeout": _longs("kill-after signal", "", "foreground preserve-status verbose"),
    "nice": _longs("adjustment"),
    "stdbuf": _longs("input output error"),
    "nohup": _longs(""),
    "time": _longs("format output", "", "append portability quiet verbose"),
    "xargs": _longs("arg-file delimiter max-args max-procs max-chars process-slot-var", "eof replace max-lines",
                    "null interactive no-run-if-empty exit show-limits verbose open-tty"),
    "sudo": _longs("close-from chdir group host prompt chroot role type command-timeout other-user user auth-type "
                   "login-class", "preserve-env", "askpass background bell edit set-home login remove-timestamp "
                   "reset-timestamp list non-interactive preserve-groups stdin shell validate"),
    "flock": _longs("timeout wait conflict-exit-code command", "",
                    "shared exclusive unlock nonblock nb close no-fork fcntl verbose"),
    "ionice": _longs("class classdata pid pgid uid", "", "ignore"),
    "chrt": _longs("sched-runtime sched-period sched-deadline", "",
                   "batch deadline fifo idle other rr reset-on-fork all-tasks max pid verbose"),
    "setsid": _longs("", "", "ctty fork wait"),
}  # fmt: skip
_RUNNER_LONGS["gtimeout"] = _RUNNER_LONGS["timeout"]
_RUNNER_LONGS["gstdbuf"] = _RUNNER_LONGS["stdbuf"]
# An option of a runner's the gate can't read (unknown, or a prefix of more than one): its opts entry.
_UNREAD_OPTION = "--?"
# Whole words that take the next one, for runners whose options are words (`arch -arch arm64`, `xcrun -sdk x`):
# `arch -arm64e` is a flag, not -e's value.
_RUNNER_WORD_VALUES = {"arch": {"-arch", "-e", "-d"}, "xcrun": {"-sdk", "-toolchain"}}
_RUNNER_LONG_VALUES = {
    "--unset",
    "--chdir",
    "--split-string",
    "--user",
    "--group",
    "--signal",
    "--kill-after",
    "--sdk",
    "--toolchain",
    "--output",
    "--format",
    "--adjustment",  # nice
    # xargs
    "--max-args", "--max-procs", "--arg-file", "--delimiter", "--eof", "--max-lines", "--max-chars",
    "--process-slot-var",
    # parallel
    "--jobs", "--joblog", "--results", "--res", "--wd", "--workdir", "--tmpdir", "--tempdir", "--delay",
    "--timeout", "--retries", "--sshlogin", "--sshloginfile", "--slf", "--env", "--colsep", "--max-replace-args",
    "--load", "--memfree", "--nice", "--tagstring", "--tag-string", "--basefile", "--bf", "--return",
    "--transferfile", "--tf", "--block", "--block-size", "--halt", "--rpl", "--termseq", "--limit",
    # flock
    "--conflict-exit-code", "--command",
}  # fmt: skip
_FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
# The words that open and close a compound command, whose inner commands may not run.
_OPENERS = {"if", "case", "for", "while", "until", "select", "repeat"}
_CLOSERS = {"fi", "esac", "done"}
_COMPOUND_WORDS = _OPENERS | _CLOSERS | {"{", "}", "!", "then", "elif", "else", "do"}
# Words a command can follow that aren't programs: zsh's `} always {`, `coproc`, a closing brace.
_HEAD_WORDS = {"}", "always", "coproc"}
# Function definitions the gate can't take a body from (`f() cmd`, `f g () {…}`, `function f g {…}`): each name
# is a program it can't read (_STATE["aliased"]).
_NAMES_DEFINED = re.compile(
    r"(?:^|(?<=[;&|\n(){}]))\s*(?:(?:then|do|else)\s+)*"
    r"(?:function(\s+[^\s(){};&|<>]+(?:[ \t]+[^\s(){};&|<>]+)*)\s*(?:\(\s*\))?\s*(\{)?"
    r"|((?:[^\s(){};&|<>$`=]+[ \t]+)*[^\s(){};&|<>$`=]+)\s*\(\s*\)\s*(\{)?)"
)
# A function definition, its name in group 1 (`function f`) or 2 (`f()`), or 3 for zsh's anonymous `() { … }`.
_FUNCTION_DEF = re.compile(
    r"(?:^|(?<=[;&|\n(){}]))\s*(?:(?:then|do|else)\s+)*"
    r"(?:function\s+([^(){};&|<>]*?)(?:\s*\(\s*\))?|([^\s(){};&|<>$`=]+)\s*\(\s*\)|(\(\s*\)))\s*\{"
)
# A function's name as the shell reads it, once quotes and backslashes are gone (`"f"`, `\f`, `f""` are f).
_FUNCTION_NAME = re.compile(r"[\w.:@+-]+")
# A positional parameter, quoted or not: `"$@"`, `$1`, `${2}`, `$*`, `$#`.
_POSITIONAL_REF = re.compile(r'"\$(?:\{([0-9@*#])\}|([0-9@*#]))"|\$(?:\{([0-9@*#])\}|([0-9@*#]))')
_SHIFTS = re.compile(r"(?<![\w$])(?:shift|set|argv)(?!\w)")
# How many function calls (each shift of the arguments counts) one command may have judged.
MAX_CALLS = 32
# zsh calls these itself (an unknown command, each prompt, a signal, the shell's exit): a body no call explains.
_HOOK_FUNCTIONS = re.compile(
    r"(?:command_not_found_handler|precmd|preexec|chpwd|periodic|zshexit|zshaddhistory|TRAP\w+)"
)
# A body that sets its own arguments (`set -- a b`, `set a b`, zsh's `argv=…`): a call's arguments aren't its `$1`.
_SETS_ARGS = re.compile(r"(?<![\w$])(?:argv(?!\w)|\d+\+?=)")  # zsh's; `set` is read by _sets_args
# A parameter expansion that assigns its name (`${x:=cat}`, zsh's `${x::=cat}`, `${(A)x::=…}`), wherever it is.
_ASSIGNING_EXPANSION = re.compile(r"\$\{(?:\([^)]*\))?([A-Za-z_]\w*)(?:::=|:?=)")
# zsh's tables of names (`commands[c]=/bin/cat`, `functions[g]=…`, `aliases[x]=…`): the name becomes a program.
_NAME_TABLES = re.compile(r"^(?:commands|functions|aliases|galiases|saliases|builtins)\[([^\]]+)\]\+?=")
# `${…}` in a word: its `[@]` or pattern is no glob of the word's own.
_BRACED = re.compile(r"\$\{[^{}]*\}")


def denied_word(kind: str) -> str:
    """The form a run's command word of ``kind`` is denied as."""
    return f"{COMMAND_WORD_FORM} ({kind})"


def _command_word_indexes(words: list[str]) -> list[int]:
    """Where ``words`` has a program to run: its first word past keywords and assignments, and past each program
    that runs the next one (``sudo -u x``, ``env A=1``, ``timeout 5``, ``nohup``) the word after its options;
    and for ``find``, the word after each ``-exec``."""
    out: list[int] = []
    i, n = 0, len(words)
    while i < n:
        while i < n and (words[i] in _KEYWORDS or words[i] in _HEAD_WORDS or _ASSIGN_ANY.match(words[i])):
            i = _past_word(words, i)
        if i < n and words[i] in ("function", "repeat"):
            i += 2  # `function f {`: then the body's first word; zsh's `repeat N cmd`
            continue
        if i >= n:
            break
        out.append(i)
        name = _runner_name(words[i])
        if name in _FIND_NAMES:
            out += [j + 1 for j in range(i + 1, n - 1) if words[j] in _FIND_EXEC]
            break
        if name not in _RUNS_NEXT:
            break
        past = _runner_end(words, i)
        if past is None:
            return out  # `command -v x` prints where x is; it runs nothing
        i = past[0]
    return out


def _runner_end(words: list[str], i: int) -> tuple[int, list[tuple[str, str | None]]] | None:
    """Past the program ``words[i]``, one of _RUNS_NEXT, and its options and their values: the index of the word it
    runs, and its options in order (``(flag, value)``; value None for a flag). None for ``command -v``/``-V``,
    which runs nothing."""
    name = _runner_name(words[i])
    takes = _RUNNER_VALUE_OPTIONS.get(name, "")
    whole = _RUNNER_WORD_VALUES.get(name, set())
    opts: list[tuple[str, str | None]] = [("--semaphore", None)] if _program(words[i]) == "sem" else []
    i += 1
    n = len(words)
    while i < n and words[i].startswith("-") and len(words[i]) > 1:
        a = words[i]
        i += 1
        if a == "--":
            break
        if name == "parallel" and re.fullmatch(r"--[A-Za-z]", a):
            a = a[1:]  # Getopt::Long reads `--a FILE` as `-a FILE`
        if name == "parallel" and a in ("-i", "--replace"):
            # Its replacement string is optional: the next word, unless that is an option (`-i ,, cp x ,,`).
            value = words[i] if i < n and not words[i].startswith("-") else None
            opts.append(("-i", value))
            i += value is not None
            continue
        if name == "command" and ("v" in a or "V" in a):
            return None
        longs = _RUNNER_LONGS.get(name)
        if a.startswith("--") and longs is not None:
            flag, eq, value = a.partition("=")
            known = [flag] if flag in longs else [o for o in longs if o.startswith(flag)]
            if len(known) != 1:
                opts.append((_UNREAD_OPTION, flag))
                continue
            kind = longs[known[0]]
            if kind == "value" and not eq:
                value, eq = (words[i] if i < n else ""), "="
                i += 1
            opts.append((known[0], value if eq and kind != "flag" else None))
        elif a in whole or (a.startswith("--") and a in _RUNNER_LONG_VALUES):
            opts.append((a, words[i] if i < n else None))
            i += 1
        elif name == "parallel" and a.startswith("--") and "=" not in a and _parallel_long(a) in _PARALLEL_LONG_VALUES:
            opts.append((_parallel_long(a), words[i] if i < n else None))  # `--wor DIR` is --workdir
            i += 1
        elif a.startswith("--"):
            flag, eq, value = a.partition("=")
            opts.append((_parallel_long(flag) if name == "parallel" else flag, value if eq else None))
        else:  # each letter its own option, as getopt reads a bundle (`-0n1` is -0 and -n 1)
            optional = _RUNNER_OPTIONAL_VALUES.get(name, "")
            for k in range(1, len(a)):
                if a[k] in optional:  # GNU xargs' `-iR`, `-e`, `-l5`: a value only in the same word
                    opts.append(("-" + a[k], a[k + 1 :] or None))
                    break
                if a[k] not in takes:
                    opts.append(("-" + a[k], None))
                elif k + 1 < len(a):
                    opts.append(("-" + a[k], a[k + 1 :]))  # `-uroot`, `-n5`
                    break
                else:
                    opts.append(("-" + a[k], words[i] if i < n else None))
                    i += 1
                    break
    if name == "flock" and any(f in ("-c", "--command") for f, _ in opts):
        return i, opts  # `flock -c 'cmd' FILE`: no command word; _run_commands runs -c's string
    return i + _RUNNER_POSITIONALS.get(name, 0), opts


# parallel's long options that take a value (Getopt::Long takes any unique prefix of one: `--wor` is --workdir).
_PARALLEL_LONG_VALUES = (
    "--jobs", "--joblog", "--results", "--wd", "--workdir", "--tmpdir", "--tempdir", "--delay", "--timeout",
    "--retries", "--sshlogin", "--sshloginfile", "--env", "--colsep", "--max-replace-args", "--load", "--memfree",
    "--nice", "--tagstring", "--basefile", "--return", "--transferfile", "--block", "--block-size", "--halt",
    "--rpl", "--termseq", "--limit", "--arg-file", "--delimiter", "--max-args", "--header", "--trim", "--arg-sep",
    "--arg-file-sep", "--id", "--semaphorename", "--semaphoretimeout", "--recstart", "--recend",
)  # fmt: skip
# parallel's --pipe and --pipepart, as Getopt::Long takes them (a unique prefix; `--pipe-part`).
_PARALLEL_PIPES = ("--pipe", "--pipepart", "--pipe-part")


def _parallel_long(flag: str) -> str:
    """parallel's long option ``flag`` as the one its unique prefix names, else as written (a flag the gate
    doesn't list: it takes no value)."""
    if flag in _PARALLEL_LONG_VALUES:
        return flag
    known = [o for o in _PARALLEL_LONG_VALUES if o.startswith(flag)] if len(flag) > 3 else []
    return known[0] if len(known) == 1 else flag


def _runner_name(word: str) -> str:
    """The program a command word runs, Homebrew's GNU names (genv, gnice, gxargs, gtime) as what they are."""
    name = _program(word)
    return "parallel" if name == "sem" else _GNU_NAMES.get(name, name)  # sem is `parallel --semaphore`


# find's names (bfs is the find a Claude Code shell runs; gfind maps to find through _GNU_NAMES), its options
# before the starting points (BSD's `-f` takes one; GNU's `-D` takes a value), the actions that write the file
# their value names, the tests that narrow what it matches, and the words that make its expression one the gate
# doesn't read (an `-o`, a `!`, a group, a regex): then every path below a starting point may match.
_FIND_NAMES = {"find", "bfs"}
_FIND_LEADING = {"-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x"}
# The words of a find that only deletes what it walks, all of it: what `rm -rf` of its start point does.
_FIND_WHOLE = {"-delete", "-rm", "-depth", "-d", "-print", "-print0", "-xdev", "-mount", "-"}
_FIND_WRITES = {"-fprint", "-fprint0", "-fls"}
_FIND_TESTS = {"-name": "names", "-iname": "inames", "-path": "paths", "-wholename": "paths", "-ipath": "ipaths",
               "-iwholename": "ipaths"}  # fmt: skip
_FIND_OPEN = {"-o", "-or", "!", "-not", "(", ")", "\\(", "\\)", "\\!", ",", "-regex", "-iregex"}
# find's (GNU, BSD and bfs) tests and actions that take the next word: never a starting point.
_FIND_VALUES = {"-type", "-xtype", "-perm", "-user", "-group", "-uid", "-gid", "-size", "-newer", "-anewer",
                "-cnewer", "-samefile", "-inum", "-links", "-used", "-fstype", "-context", "-regextype", "-lname",
                "-ilname", "-printf", "-limit", "-xattrname", "-flags", "-since"}  # fmt: skip
# Time tests that take a value: -amin, -mtime, -Bnewer, -newermt, bfs's -Bsince…
_FIND_TIME_TEST = re.compile(r"-(?:[aBcm](?:min|time|newer|since)|newer[aBcmt][aBcmt])")
# fd's commands (`-x`/`--exec` for each match, `-X`/`--exec-batch` for all), and its options that take a value.
_FD_NAMES = {"fd", "fdfind"}
_FD_EXEC = {"-x", "--exec", "-X", "--exec-batch"}
_FD_VALUES = {"-e", "--extension", "-t", "--type", "-d", "--max-depth", "--min-depth", "--exact-depth", "-E",
              "--exclude", "-S", "--size", "-j", "--threads", "-c", "--color", "-o", "--owner", "--changed-within",
              "--changed-before", "--base-directory", "--search-path", "--max-results", "--ignore-file",
              "--path-separator", "--batch-size"}  # fmt: skip
# What stands for each path a find matches in a word of its command (`{}`), and for the folder holding it (an
# -execdir command's folder): the k-th FindSpec in _STATE["found"], between MATCH (or MATCH_FOLDER) marks.
_FOUND_TOKEN = re.compile("([\ue013\ue014\ue016])(\\d+)\\1")
# A path below a folder a lister prints (`find docs | xargs rm`, parallel's --results): the folder is written
# anywhere below (TREE).
_BELOW = "\ue015"
# Where parallel's command ends and its argument lists start (`::::` takes files of arguments).
_PARALLEL_ARGS = {":::", "::::", ":::+", "::::+"}
# parallel's replacement strings that put in an argument as it is: `{}`, `{1}`, `{2}`…
_PARALLEL_SLOT = re.compile(r"\{(\d*)\}")
# The job's number and slot (`{#}`, `{%}`): digits.
_PARALLEL_NUMBER = re.compile(r"\{[#%]\}")
# Any other (`{.}`, `{/}`, `{//}`, `{/.}`, `{2.}`, `{=s/x/y/=}`, --plus's `{%.x}`, --rpl's own `{Z}`): what it puts in
# the gate doesn't work out. Not a brace list (`{a,b}`: the shell's), nor `${x}`.
_PARALLEL_OTHER = re.compile(r"(?<!\$)\{=.*?=\}|(?<!\$)\{(?!\d*\}|[#%]\})[^{},\s]*\}")
# The options that cut the input into more than one command (`-n 2`, `-L 1`, `-E EOF`, `-s 40`; parallel's `-X`,
# `-m`, `-N`): any argument may then be the last of one command.
_XARGS_BATCHES = {"-n", "-L", "-l", "-s", "-E", "-e", "-x", "--max-args", "--max-lines", "--max-chars", "--eof"}
_PARALLEL_BATCHES = {
    "-n", "-N", "-X", "-m", "-L", "-l", "-s", "--xargs", "--max-args", "--max-replace-args", "--max-lines",
    "--max-chars",
}  # fmt: skip
# How many commands _run_commands looks at in one segment (`env -S` nests; each `find -exec` adds one), and how
# many of the operands xargs or parallel is given it tries one by one (past that, one the gate can't know).
_MAX_RUN_COMMANDS = 64
_MAX_OPERANDS = 16


def _match_token(k: int) -> str:
    return f"{MATCH}{k}{MATCH}"


def _folder_token(k: int) -> str:
    return f"{MATCH_FOLDER}{k}{MATCH_FOLDER}"


def _name_token(k: int) -> str:
    return f"{MATCH_NAME}{k}{MATCH_NAME}"


def _run_commands(words: list[str], cwd: str, fed: str | None = None) -> list[tuple[list[str], list[str], str]]:
    """What a command runs, for the write judge: ``(its words, files it writes besides, its folder)`` for the
    command past its keywords, assignments and the programs that run the next one (``env``, ``nohup``, ``timeout
    5``, ``nice -n 5``, ``stdbuf -o0``, ``sudo -u x``, ``flock F``), each with its options' values; ``env -C DIR``
    (and ``sudo -D``, ``parallel --wd``) moving the folder, ``env -S '…'`` (and ``flock -c``) the words of its
    string; what ``xargs`` and ``parallel`` run with the operands they are given (:func:`_fed_commands`); and each
    command ``find`` or ``fd`` runs (:func:`_find_commands`). A runner's own output file (``time -o``, ``find
    -fprint``, ``parallel --joblog``) is a file it writes, and ``sudo -e`` writes each file it names. Run as
    written, ``nice -n 5 tee x`` was judged as the program ``-n`` (F11 of #842's review)."""
    out: list[tuple[list[str], list[str], str]] = []
    todo = [(words, cwd)]
    while todo and len(out) < _MAX_RUN_COMMANDS:
        words, cwd = todo.pop(0)
        i, n = 0, len(words)
        while i < n:
            while i < n and (words[i] in _KEYWORDS or words[i] in _HEAD_WORDS or _ASSIGN_ANY.match(words[i])):
                i = _past_word(words, i)
            if i >= n:
                break
            name = _runner_name(words[i])
            if name in _FIND_NAMES or name in _FD_NAMES:
                found, files = (_find_commands if name in _FIND_NAMES else _fd_commands)(words[i + 1 :], cwd)
                out += [([], [f], cwd) for f in files]
                todo += found
                break
            if name not in _RUNS_NEXT:
                out.append((words[i:], [], cwd))
                if _runs_unseen(words[i:]):
                    out.append(([], [UNSEEN_INPUT], cwd))  # `cat list | xargs sh -c`: a command no one can read
                break
            past = _runner_end(words, i)
            if past is None:
                break
            i, opts = past
            flags = {flag for flag, _ in opts}
            split: list[str] | None = None
            moved: list[str] = []
            for flag, value in opts:
                if flag == _UNREAD_OPTION:
                    out.append(([], [UNSEEN_INPUT], cwd))  # which word it runs is unknown: fail closed
                    continue
                if value is None:
                    continue
                if (name, flag) in (("env", "-C"), ("env", "--chdir"), ("sudo", "-D"), ("sudo", "--chdir")):
                    moved = [_into(cwd, one) for one in _substitute(value)]  # each value it can take
                elif name == "env" and flag in ("-S", "--split-string"):
                    # env reads every option first, so a -C after it still counts; BSD env's `\_` is a space.
                    # The string's words are env's own again (`-S '-C ~ cp x' .zshrc`): read them as env's.
                    split = ["env", *_tokens(value.replace("\\_", " ")), *words[i:]]
                elif name == "flock" and flag in ("-c", "--command"):
                    split = ["sh", "-c", value]  # `flock -c 'cmd' FILE`: the shell runs its string
                elif name == "time" and flag in ("-o", "--output"):
                    out.append(([], [value], cwd))
            if name == "sudo" and flags & {"-e", "--edit"}:
                out.append(([], words[i:], cwd))  # sudoedit: it writes each file it names
                break
            if name == "flock" and split is None and words[i : i + 1] in (["-c"], ["--command"]):
                split = ["sh", "-c", *words[i + 1 : i + 2]]  # `flock FILE -c 'cmd'`
            if split is not None or moved:
                todo[:0] = [(split if split is not None else words[i:], folder) for folder in moved or [cwd]]
                break
            if name in ("xargs", "parallel"):
                fed_runs, files, folders = _fed_commands(name, opts, words[i:], cwd, fed)
                out += [([], [f], cwd) for f in files]
                todo[:0] = [(command, folder) for command in fed_runs for folder in folders]
                break
    return out


def _runs_unseen(command: list[str]) -> bool:
    """Whether ``command`` runs something xargs or parallel put in from input the gate can't read, or from below a
    lister's folder: its program word, a shell's ``-c`` script, or what ``eval`` runs."""
    marks = (UNSEEN_INPUT, _BELOW)
    if any(m in command[0] for m in marks):
        return True
    name = _program(command[0])
    script = _shell_script(command[1:], name) if name in _SHELLS else None
    if name == "eval":
        script = " ".join(command[1:])
    return script is not None and any(m in script for m in marks)


def _fed_commands(
    name: str, opts: list[tuple[str, str | None]], command: list[str], cwd: str, fed: str | None
) -> tuple[list[list[str]], list[str], list[str]]:
    """The commands ``xargs`` or ``parallel`` runs, given ``command`` after its options: each with the arguments it
    is given put in (in place of ``-I R``'s ``R``, or parallel's ``{}``/``{1}``), else after it. From parallel's
    ``:::`` lists, each combination of one word from each (``parallel cp ::: a ::: b`` runs ``cp a b``); from a pipe,
    what :func:`_fed_sources` reads in it (a lister's folders as a path below each); from ``-a FILE``, ``::::`` or
    anything else, one the gate can't know (UNSEEN_INPUT). parallel with no command runs each combination; with
    ``--pipe`` a shell runs what is piped in; ``--semaphore`` (``sem``) runs its command once. Any replacement
    string but ``{}`` and ``{N}`` (``{.}``, ``{//}``, ``{=perl=}``, --plus's and --rpl's) puts in what the gate
    can't work out. Where the input is cut into several commands (``-n 2``, ``-L 1``, ``-E EOF``, ``-X``), any
    argument may be one command's last (``cp``'s destination). Also the files it writes itself (``--joblog``,
    below ``--results``) and the folders it runs in (``--wd``)."""
    files: list[str] = []
    folders = [cwd]
    replace: str | None = None
    colsep: str | None = None
    from_file = piped = semaphore = batches = trim = whole = False
    seps, file_seps = {":::", ":::+"}, {"::::", "::::+"}  # where its argument lists start (`--arg-sep ,,`)
    size = 0  # how many arguments each command is given (`-N 2`), 0 for all it can take
    # How it cuts its input into arguments: at blanks (xargs), at each line (xargs -I, parallel), not at all
    # (-0, the whole input one argument), or at a delimiter (-d).
    cut: str | None = "line" if name == "parallel" else None
    for flag, value in opts:
        if flag in ("-0", "--null") or (name == "parallel" and flag == "--null"):
            cut = "\0"  # each name ends at a NUL
        elif flag in ("-d", "--delimiter") and value:
            cut = _unescape(value)[:1] or None
        if flag in ("-I", "-J") and value:
            replace = value
            whole = flag == "-J"  # BSD's -J: every argument (or a batch's) in place of its string, cut at blanks
        elif flag in ("--replace", "-i"):
            replace = value or "{}"  # GNU's `--replace[=R]`, `-i`, `-iR`
        elif flag in ("-a", "--arg-file"):
            from_file = True
        elif name == "parallel" and (
            flag == "--spreadstdin" or (len(flag) >= 5 and any(o.startswith(flag) for o in _PARALLEL_PIPES))
        ):  # Getopt::Long takes a prefix: `--pip`, `--pipe-p`
            piped = True
            from_file = from_file or flag.startswith(("--pipep", "--pipe-p"))
        elif name == "parallel" and flag == "--trim":
            trim = True
        elif name == "parallel" and value and flag == "--arg-sep":
            seps.add(value)
        elif name == "parallel" and value and flag == "--arg-file-sep":
            file_seps.add(value)
        elif name == "parallel" and flag == "--semaphore":
            semaphore = True
        elif name == "parallel" and value is not None and flag == "--joblog":
            files.append(value)
        elif name == "parallel" and value is not None and flag in ("--results", "--res"):
            files.append(f"{value.rstrip('/')}/{_BELOW}")
        elif name == "parallel" and value and value != "..." and flag in ("--wd", "--workdir"):
            folders = [_into(cwd, one) for one in _substitute(value)]
        elif name == "parallel" and value is not None and flag in ("--tmpdir", "--tempdir"):
            files.append(f"{value.rstrip('/')}/{_BELOW}")  # its temporary files go below it
        elif name == "parallel" and flag in ("--colsep", "-C"):
            colsep = value
        if flag in (_PARALLEL_BATCHES if name == "parallel" else _XARGS_BATCHES):
            batches = True
            size = int(value) if value and value.isdigit() and flag in ("-n", "-N", "-L", "--max-args") else 0
    if name == "xargs" and replace is not None and not any(replace in w for w in command):
        # BSD xargs appends what it reads when -I's or -J's string isn't in the command (review of #855, round
        # 4): as plain xargs, any of it may be the last word.
        replace, batches = None, True
    if semaphore:
        return [command], files, folders  # `sem cmd`: run once, as written
    if piped:
        # `… | parallel --pipe sh`: the shell runs what is piped in. Past a launcher (`env sh`, `timeout 5 bash`),
        # a one-word command line split (`'sh -s'`); an interpreter, or a shell given a script, runs what the
        # gate can't read (review of #855, round 4).
        # The words after a one-word command line are its own (`--pipe 'bash -s' ~/.zshrc`: review of #855,
        # round 5).
        inner = [*_tokens(command[0]), *command[1:]] if command and re.search(r"\s", command[0]) else command
        while inner and _runner_name(inner[0]) in _RUNS_NEXT - {"xargs", "parallel"}:  # those read the pipe
            past = _runner_end(inner, 0)
            if past is None:
                break
            inner = inner[past[0] :]
        program = _program(inner[0]) if inner else ""
        if program in _SHELLS and _shell_stdin_program(inner):
            texts = [] if from_file else _fed_texts(fed)
            given = _stdin_args(inner)
            return [["sh", "-c", text, *given] for text in texts or [UNSEEN_INPUT]], files, folders
        if program in _SHELLS or _INTERPRETER.match(program):
            return [["sh", "-c", UNSEEN_INPUT]], files, folders
        return [inner], files, folders  # `--pipe 'xargs cp x'`: it reads what is piped in
    jobs: list[list[str]] = []  # the arguments each command it runs is given
    operands: list[str] = []
    # xargs' input read each way it may be (zsh's echo and bash's, BSD's xargs and GNU's): each is one command's
    # arguments, in order, so its last stays the last (`cp`'s destination). None: just `operands`, in one.
    readings: list[list[str]] | None = None
    starts = seps | file_seps | {sep + "+" for sep in seps | file_seps}
    if name == "parallel" and any(w in starts for w in command):
        at = next(k for k, w in enumerate(command) if w in starts)
        command, lists = command[:at], command[at:]
        groups: list[list[str]] = [[UNSEEN_INPUT]] if from_file else []  # `-a FILE` is one more source
        for word in lists:
            if word in starts:  # `:::+` pairs with the group before: read as `:::`, every pairing
                files_group = word in file_seps or (word.endswith("+") and word[:-1] in file_seps)
                groups.append([UNSEEN_INPUT] if files_group else [])
            elif groups[-1] != [UNSEEN_INPUT]:
                groups[-1].append(word)
        import itertools

        combos = list(itertools.islice(itertools.product(*[g or [""] for g in groups]), _MAX_OPERANDS + 1))
        jobs = [[w for w in combo if w] for combo in combos[:_MAX_OPERANDS]]
        if len(combos) > _MAX_OPERANDS:
            jobs.append([UNSEEN_INPUT])
        operands = list(dict.fromkeys(w for job in jobs for w in job))
    else:
        if not from_file:
            printed, roots = _fed_sources(fed)
            texts = _fed_texts(fed)
            if texts and (replace is not None and cut is None and not whole):
                cut = "line"  # -I takes each whole line, its leading blanks dropped
            if texts and cut is not None:
                printed = []
                for text in texts:
                    if cut == "line":
                        # Each line, its blanks dropped at the start (GNU) and at both ends (BSD), and as xargs
                        # takes quotes off it.
                        for line in text.split("\n"):
                            if line.strip():
                                dequoted = _xargs_words(line) or []
                                printed += [line.lstrip(), line.strip(), *(dequoted if len(dequoted) == 1 else [])]
                    else:  # at NULs (-0) or the delimiter (-d), and without the newline echo ends its text with
                        pieces = [one for one in text.split(cut) if one]
                        printed += [*pieces, *(p.rstrip("\n") for p in pieces if p.rstrip("\n"))]
            operands = printed + [f"{root.rstrip('/')}/{_BELOW}" for root in roots]
            if texts and cut is None and not roots:
                readings = []
                for text in texts:
                    exact = _xargs_words(text)
                    readings += [[UNSEEN_INPUT] if exact is None else exact, _loose_words(text)]
        # No name holds a NUL: what is on either side of one is a name of its own.
        operands = list(dict.fromkeys(p for op in operands for p in op.split("\0") if p))
        if from_file or len(operands) > _MAX_OPERANDS:
            operands = [*operands[:_MAX_OPERANDS], UNSEEN_INPUT]
            readings = None
        jobs = [[op] for op in operands]
        if name == "parallel":  # a line is one argument; read as words too, where it is more than one
            jobs += [words for op in operands if len(words := _xargs_words(op) or []) > 1]
    if name == "parallel" and batches and len(operands) > 1:
        # Each command is given the next `size` arguments (all, with no count): any run of them, from any start.
        width = size or len(operands)
        jobs += [operands[k : k + width] for k in range(len(operands)) if len(operands[k : k + width]) > 1]
    if trim:
        jobs += [t for job in jobs if (t := [a.strip() for a in job]) != job]  # `--trim lr`: blanks taken off
    if colsep is not None and jobs:
        # Each column is a `{1}`, `{2}`…: judged as a job's arguments of their own, beside the whole line. A
        # separator other than plain text (`\t` too) or a plain class (`[,;]`), which perl and Python read
        # alike, leaves what the columns are unknown (`'\v'`, `'[[:space:]]'`: review of #855, round 4).
        literal = colsep.replace("\\t", "\t")
        if re.fullmatch(r"[^\\\[\]().*+?{}|^$]+|\[[^\[\]\\:^]+\]", literal):
            split = [[c for arg in job for c in re.split(literal, arg) if c] for job in jobs]
        else:
            split = [[UNSEEN_INPUT]]
        jobs += [job for job in split if job not in jobs]
        operands = list(dict.fromkeys([*operands, *(w for job in split for w in job)]))
    if name == "parallel" and len(command) == 1 and re.search(r"\s", command[0]):
        command = _tokens(command[0])  # `parallel 'cp x {}' ::: F`: a command line, run by its shell
    if name == "parallel" and not command:
        return [_tokens(" ".join(job)) for job in jobs], files, folders  # each combination is a command
    if not command:
        return [], files, folders  # xargs runs echo
    # Where the input is cut into several commands, any argument may be the last one's (`cp`'s destination).
    last = [[*command, *(o for o in operands if o != op), op] for op in operands] if batches else []
    if name == "parallel":
        if any(_parallel_slots(w, replace) for w in command):
            filled = [[x for w in command for x in _fill_slots(w, job, replace)] for job in jobs]
            # `parallel {} ::: 'cp x y'`: a word that is a whole command line, run by its shell
            return [_tokens(f[0]) if len(f) == 1 and re.search(r"\s", f[0]) else f for f in filled], files, folders
        # And as written: with no input GNU xargs runs it once bare, and its last word may be the destination.
        return [command, *([*command, *job] for job in jobs), *last], files, folders
    if replace is not None:
        runs = [[w.replace(replace, op) for w in command] for op in operands]
        if whole or batches:
            # `-J% -n2 cp %`, `-I{} -L2`: a batch of arguments goes where the string is, so any of them may be
            # the last there (`cp`'s destination: review of #855, round 5).
            words = list(dict.fromkeys([*operands, *(w for w in _fed_sources(fed)[0] if w not in operands)]))
            words = [*words[:_MAX_OPERANDS], *([UNSEEN_INPUT] if len(words) > _MAX_OPERANDS else [])]
            for op in words:
                given = [*(o for o in words if o != op), op]
                runs.append([x for w in command for x in (given if w == replace else [w.replace(replace, op)])])
        return runs or [command], files, folders
    if not operands:
        return [command], files, folders
    runs = [[*command, *one] for one in dict.fromkeys(map(tuple, readings))] if readings else [[*command, *operands]]
    return [command, *runs, *last], files, folders


def _parallel_slots(word: str, replace: str | None) -> bool:
    """Whether ``word`` holds one of parallel's replacement strings (``replace`` is ``-I``'s)."""
    slot = _PARALLEL_SLOT.search(word) or _PARALLEL_OTHER.search(word) or _PARALLEL_NUMBER.search(word)
    return bool(slot or (replace and replace in word))


def _fill_slots(word: str, job: list[str], replace: str | None) -> list[str]:
    """``word`` with parallel's replacement strings filled from one job's arguments: ``{}`` (or ``-I``'s string)
    alone is each argument as a word of its own, inside a word all of them; ``{N}`` the N-th; any other the gate
    can't work out (UNSEEN_INPUT)."""
    if word in ("{}", replace):
        return job
    word = _PARALLEL_NUMBER.sub("1", _PARALLEL_OTHER.sub(UNSEEN_INPUT, word))

    def plain(m: re.Match[str]) -> str:
        n = int(m[1]) if m[1] else 0
        return " ".join(job) if not n else (job[n - 1] if n <= len(job) else "")

    word = _PARALLEL_SLOT.sub(plain, word)
    return [word.replace(replace, " ".join(job)) if replace else word]


def _exec_end(args: list[str], at: int) -> int:
    """Where the find command starting at ``args[at]`` ends: its `;` (macOS find ends one at any word that starts
    with `;`: `';x'`), or a `+` right after `{}`; past the end when there is none."""
    end = at
    while end < len(args) and not (args[end].startswith(";") or args[end] == "\\;"):
        if args[end] == "+" and end > at and args[end - 1] == "{}":
            break
        end += 1
    return end


def _find_test_value(value: str) -> str | None:
    """A ``-name``/``-path`` test's pattern as find gets it, or None when the gate can't read it: a variable it
    can't fill in (or one with more than one value), or a pattern find reads otherwise than :mod:`fnmatch` does
    (a backslash, a character class ``[[:alpha:]]``, a ``[^…]`` or ``[=…=]``). An unread test matches anything."""
    if "$" in value or "`" in value:
        values = _substitute(value)
        if len(values) != 1 or "$" in values[0] or "`" in values[0]:
            return None
        value = values[0]
    if "\\" in value or any(t in value for t in ("[[:", "[^", "[=", "[.")):
        return None
    return value


# A word's plain variables (`$TMPDIR`, `${HOME}`): a starting point the gate resolves from the environment. What a
# word holds besides them (a command's output, `${x:-…}`, a backtick) the gate can't read here.
_PLAIN_VAR = re.compile(r"\$(?:\{(?!__scout_)[A-Za-z_]\w*\}|(?!__scout_)[A-Za-z_]\w*)")


def _find_word(word: str) -> tuple[str, bool]:
    """A find expression word as find gets it, and whether the gate can't tell what it is: a word holding a
    variable the command set is put in (``a=-delete; find x $a``); one it can't fill in that starts with ``-``, or
    holds anything but plain variables (``$(echo -delete)``, ``-${:-delete}``), may be any action."""
    if "$" not in word and "`" not in word:
        return word, False
    values = _substitute(word)
    if len(values) == 1 and "$" not in values[0] and "`" not in values[0]:
        return values[0], False
    if len(values) == 1 and not word.startswith("-") and not re.search(r"[$`]", _PLAIN_VAR.sub("", values[0])):
        return values[0], False  # a starting point from the environment, resolved by the gate
    return word, True


def _find_commands(args: list[str], cwd: str) -> tuple[list[tuple[list[str], str]], list[str]]:
    """The commands a ``find args`` runs, each with the folder it runs in, and the files its actions write.

    A word's ``{}`` becomes a token for each path the find matches (one :class:`FindSpec` per starting point, in
    _STATE["found"]), so the write judge asks the gate about each match (:class:`FoundWrite`): ``-exec cp x {}``
    writes each match, ``-delete`` (bfs's ``-rm``) removes each. An ``-execdir``/``-okdir`` command runs in the
    folder of each match, at any depth (B3 of #855's review), its ``{}`` the match's ``./NAME`` there. Read
    strictly: an ``-exec`` inside another's words runs too, and a ``+`` not after ``{}`` may end one (`-exec true
    + -exec cp …`); every word of the expression that is no option or value is a starting point, as bfs takes it
    (``find -name x ~ -delete``), and so is ``-f PATH`` anywhere."""
    from scout.kb import raw_read

    i, n = 0, len(args)
    roots: list[str] = []
    follow = False
    while i < n and (args[i] in _FIND_LEADING or args[i] in ("-f", "-D") or re.fullmatch(r"-O\d*", args[i])):
        follow = follow or args[i] == "-L"
        if args[i] == "-f" and i + 1 < n:
            roots.append(args[i + 1])  # BSD's `-f path`: a starting point
        i += 2 if args[i] in ("-f", "-D") else 1
    if i < n and args[i] == "--":
        i += 1  # `find -- ~ …`: the options end, the starting points follow
    spans: list[tuple[str, int, int]] = []
    files: list[str] = []
    tests: dict[str, list[str]] = {"names": [], "inames": [], "paths": [], "ipaths": []}
    depths: dict[str, int] = {}
    opened = deletes = unread = False
    # Words the gate can't read that may be a starting point or an action: each is both, an action judged as the
    # strictest one, a removal of what the other starting points (or `.`) match.
    unknown_roots: list[str] = []
    narrowed = False  # any word but a starting point, -delete or an action that changes nothing
    while i < n:
        a, unknown = _find_word(args[i])
        i += 1
        narrowed = narrowed or unknown or a in _FIND_OPEN or (a.startswith("-") and a not in _FIND_WHOLE)
        if unknown and a.startswith("-"):
            deletes = True  # an action the gate can't read (`-${:-delete}`): judged as a removal of each match
            continue
        if unknown:
            unknown_roots.append(a)
        if a in _FIND_EXEC:
            end = _exec_end(args, i)
            spans.append((a, i, end))
            i = end + 1
        elif a in _FIND_WRITES and i < n:
            files.append(args[i])
            i += 1
        elif a == "-fprintf" and i < n:
            files.append(args[i])  # -fprintf FILE FORMAT
            i += 2
        elif a in _FIND_TESTS and i < n:
            value = _find_test_value(args[i])
            if value is not None:
                tests[_FIND_TESTS[a]].append(value)
            unread = unread or value is None
            i += 1
        elif a in ("-maxdepth", "-mindepth") and i < n:
            if args[i].isdigit():
                depths[a] = int(args[i])
            i += 1
        elif a == "-files0-from" and i < n:
            roots.append(UNSEEN_INPUT)  # starting points from a file
            i += 1
        elif a == "-f" and i < n:
            roots.append(args[i])  # bfs's `-f PATH`, after a starting point too
            i += 1
        elif a in ("-delete", "-rm"):
            deletes = True
        elif a in ("-follow", "-L"):
            follow = True  # bfs reads -L and -H after a starting point too
        elif a in ("-regex", "-iregex") and i < n:
            opened = True
            i += 1
        elif a in _FIND_OPEN or a == "-exclude":
            opened = True  # bfs's `-exclude EXPR`: what it leaves out the gate doesn't read
        elif (
            a in _FIND_VALUES
            or _FIND_TIME_TEST.fullmatch(a)
            or (a == "-depth" and args[i : i + 1] != [] and args[i].isdigit())
        ):
            i += 1  # a test's value, not a starting point
        elif not a.startswith("-") or a == "-":
            roots.append(a)
    for action, start, end in list(spans):  # strictly: what the words inside a command could also be
        for k in range(start, end):
            if args[k] in _FIND_EXEC:
                spans.append((args[k], k + 1, _exec_end(args, k + 1)))
            elif args[k] == "+":
                spans.append((action, start, k))
    expanded = [one for root in roots for one in (raw_read.brace_expand(root) or [root])]
    if unknown_roots and all(root in unknown_roots for root in roots):
        expanded.append(".")  # each may be an action, leaving find no starting point but its folder
    commands: list[tuple[list[str], str]] = []
    for root in expanded or ["."]:
        k = len(_STATE["found"])
        _STATE["found"].append(
            FindSpec(
                root=root,
                cwd=cwd,
                names=() if opened else tuple(tests["names"]),
                inames=() if opened else tuple(tests["inames"]),
                paths=() if opened else tuple(tests["paths"]),
                ipaths=() if opened else tuple(tests["ipaths"]),
                maxdepth=depths.get("-maxdepth"),
                mindepth=0 if opened else depths.get("-mindepth", 0),
                follow=follow,
                unread=opened or unread,
                whole=deletes and not (narrowed or follow or spans or files or unknown_roots),
            )
        )
        for action, start, end in spans:
            # With `{} +` one command is given every match, from every starting point: any match may be its last
            # word (`find /tmp/x ~/.zshrc -maxdepth 0 -exec cp {} +` copies onto ~/.zshrc: review of #855, round
            # 3), so it is also judged given each match twice.
            batched = end < n and args[end] == "+" and end > start and args[end - 1] == "{}"
            if action in ("-exec", "-ok"):
                folder, given = cwd, _match_token(k)
            else:  # in the match's folder, `{}` is `./NAME`
                folder, given = _folder_token(k) + "/", "./" + _name_token(k)
            commands.append(([w.replace("{}", given) for w in args[start:end]], folder))
            if batched:
                twice = [w.replace("{}", given) for w in args[start : end - 1]] + [given, given]
                commands.append((twice, folder))
        if deletes or (unknown_roots and root not in unknown_roots):
            commands.append((["rm", "-r", _match_token(k)], cwd))
    return commands, files


def _fd_commands(args: list[str], cwd: str) -> tuple[list[tuple[list[str], str]], list[str]]:
    """The commands an ``fd args`` runs (``-x``/``-X``, up to a `;`), each match's placeholders (``{}``, ``{.}``,
    ``{/}``, ``{/.}``: the match; ``{//}``: its folder) as :func:`_find_commands` puts them. Its pattern is a
    regex the gate doesn't read: any path below a starting point may match."""
    i, n = 0, len(args)
    plain: list[str] = []
    spans: list[tuple[int, int]] = []
    maxdepth: int | None = None
    while i < n:
        a = args[i]
        i += 1
        if a in _FD_EXEC:
            end = i
            while end < n and not (args[end].startswith(";") or args[end] == "\\;"):
                end += 1
            spans.append((i, end))
            i = end + 1
        elif a in _FD_VALUES and i < n:
            if a in ("-d", "--max-depth") and args[i].isdigit():
                maxdepth = int(args[i])
            i += 1
        elif not a.startswith("-") or a == "-":
            plain.append(a)
    commands: list[tuple[list[str], str]] = []
    for root in plain[1:] or ["."]:
        k = len(_STATE["found"])
        _STATE["found"].append(FindSpec(root=root, cwd=cwd, maxdepth=maxdepth))
        match = _match_token(k)
        for start, end in spans:
            command = [
                w.replace("{//}", _folder_token(k)).replace("{/.}", match).replace("{/}", match)
                .replace("{.}", match).replace("{}", match)
                for w in args[start:end]
            ]  # fmt: skip
            commands.append((command, cwd))
    return commands, []


def _found_kind(path: str, kind: WriteKind, cwd: str) -> tuple[str, WriteKind, str]:
    """``(path, kind, cwd)`` to ask _PROTECT about ``path``: as written, unless it holds a find's match token (each
    match the find makes: :class:`FoundWrite`), with text before it (a folder written below, or a prefix), or the
    _BELOW mark (its folder written below, TREE)."""
    full = path if path.startswith(("/", "~", "$", MATCH, MATCH_FOLDER)) else cwd + path
    m = _FOUND_TOKEN.search(full)
    if m is not None and m.start() == 0:
        spec: FindSpec = _STATE["found"][int(m[2])]
        return spec.root, FoundWrite(spec, _FOUND_TOKEN.sub(lambda t: t[1], full), removes=kind is True), spec.cwd
    at = m.start() if m is not None else full.find(_BELOW)
    if at < 0:
        return path, kind, cwd
    head = full[:at]
    if head.endswith("/"):
        return head.rstrip("/") or "/", TREE, ""
    return head, PREFIX, ""


def _past_word(words: list[str], i: int) -> int:
    """The index after ``words[i]``, and after the words an unclosed ``${`` in it runs on into (``n=${n%% *}`` is
    two words to the tokenizer, one to the shell)."""
    depth = 0
    while i < len(words):
        depth += words[i].count("${") - words[i].count("}")
        i += 1
        if depth <= 0:
            break
    return i


def _word_verdict(word: str, literal: str) -> str | list[list[str]] | None:
    """What a command word becomes: None when it is as written (or a COMMAND_WORD_KINDS word let be), its words
    once the shell has filled it in (one list for each value it can take), or the form it is denied as. ``literal``
    is the same word with what its quotes keep literal shielded (see _SHIELD), so a quoted `?` or `$` is text."""
    if literal in ("[", "[[") or _BUILT_HEAD.match(word):
        return None  # a test; `$v=x`, which _name_escape denies as an assignment to a name built at run time
    if literal.startswith("=") and len(literal) > 1:
        return [[word[1:]]]  # zsh's `=git` is git's path
    bare = _BRACED.sub("", literal)
    glob = bool(_GLOB_CHARS.search(bare) or _BRACE_LIST.search(bare))
    if "$" not in literal and "`" not in literal:
        return denied_word("glob") if glob else None
    if "`" in literal or "$__scout_" in literal:
        return denied_word("substitution")  # what a command prints: `$(…)`, `<(…)`, backticks
    if glob:
        return denied_word("glob")
    texts, at, kinds, sourced = [""], 0, [], []
    for m in _WORD_REF.finditer(literal):
        texts = [t + _unshield(literal[at : m.start()]) for t in texts]
        at = m.end()
        kind, values = _reference(m, literal)
        if kind == "sourced":
            kind = "literal"
            sourced.append(SOURCED_WORD)
        if kind == "literal":
            texts = [t + v for t in texts for v in values]
            if len(texts) > MAX_CHECKED_PATHS:
                return denied_word("too_many")
        elif kind in COMMAND_WORD_KINDS:
            kinds.append(kind)
        else:
            return denied_word(kind)
    for kind in dict.fromkeys([*kinds, *sourced]):
        form = _consult(kind)
        if form is not None:
            return form
    if kinds:
        return [[_UNKNOWN_READER]]  # let be: a program that may read every operand it is given
    return [(t + _unshield(literal[at:])).split() for t in texts]


def _reference(m: re.Match[str], word: str) -> tuple[str, list[str]]:
    """What one ``$…`` in a word is: ("literal", its values), a COMMAND_WORD_KINDS kind, or the kind of word it is
    denied as ("modifier", "special", "computed", "unassigned")."""
    if m[0] == "$":
        return "literal", ["$"]
    braced, name = m[1], m[2]
    if braced is not None:
        if braced in ("@", "*") or braced.isdigit():
            return _positional()
        whole = re.fullmatch(r"([A-Za-z_]\w*)\[[@*]\]", braced)  # `${cmd[@]}`: every word of an array
        if whole is not None:
            braced = whole[1]
        if not _PLAIN_NAME.fullmatch(braced):
            return "modifier", []  # `${(L)c}`, `${c:l}`, `${c//x/y}`, `${#c}`, `${!c}`, `${c:-x}`
        name = braced
    elif name is None:
        return _positional() if m[3].isdigit() or m[3] in "@*" else ("special", [])  # `$$`, `$?`, `$-`…
    elif word[m.end() : m.end() + 1] in ("[", ":"):
        return "modifier", []  # zsh's `$c[1,4]`, `$c:l`
    if name in _PLACES:
        return "literal", [_PLACES[name]]
    kind, values = _STATE["words"].get(name, ("unassigned", []))
    return kind, values


def _positional() -> tuple[str, list[str]]:
    """`$1`, `$@`: a function's argument (WRAPPER_WORD) in the body of a function the command defines (recorded
    unless its calls are judged, see _function_spans); anywhere else (`set -- cat x; "$@"`, a hook's body, one
    whose name the gate couldn't read) nothing the command set."""
    return (WRAPPER_WORD, []) if _STATE["defining"] else ("unassigned", [])


def _value_kind(value: str) -> tuple[str, list[str]]:
    """What a variable assigned ``value`` is as a command word: ("literal", the values it can take), "expansion"
    (a substitution, another variable, an argument), or "computed" (a glob, a flag, a modifier)."""
    if "`" in value or "$__scout_" in value:
        return ASSIGNED_WORD, []
    texts, at = [""], 0
    for m in _WORD_REF.finditer(value):
        if _GLOB_CHARS.search(value[at : m.start()]):
            return "computed", []
        texts = [t + value[at : m.start()] for t in texts]
        at = m.end()
        kind, values = _reference(m, value)
        if kind in ("literal", "sourced"):
            # A value can outgrow the text only by building on itself (`a=$a$a`, thirty times over is gigabytes):
            # past the script cap it is no program name, and copying it would outlast the deadline.
            if len(texts) * len(values) > MAX_CHECKED_PATHS or (
                sum(map(len, texts)) * len(values) + len(texts) * sum(map(len, values)) > MAX_SCRIPT_BYTES
            ):
                return "computed", []
            texts = [t + v for t in texts for v in values]
        elif kind in ("modifier", "special", "computed"):
            return "computed", []
        else:
            return ASSIGNED_WORD, []  # another variable (one the command doesn't set too), an argument
    if _GLOB_CHARS.search(value[at:]):
        return "computed", []
    return "literal", [t + value[at:] for t in texts]


_Words = dict[str, tuple[str, list[str]]]


def _enter_body(depth: int) -> _Words:
    """A function body starts, walked at ``depth``: what the command has set so far, to go back to (_leave_body)."""
    _STATE["locals"].append(set())
    _STATE["escaped"].append({})
    _STATE["body_depths"].append(depth)
    return dict(_STATE["words"])


def _leave_body(saved: _Words, marks: dict[str, list[tuple[str, list[str]] | None]] | None) -> None:
    """A function body ends, and the caller's variables come back. For a call (``marks``), each name the body set
    while it wasn't the body's own (before a ``local``, or with ``typeset -g``/``-x``: zsh shares the shell's
    globals) is kept with what the body left in it, for :func:`_mark_caller`; a definition's walk leaves the
    caller as it was, since only a call runs the body."""
    _STATE["locals"].pop()
    _STATE["body_depths"].pop()
    escaped: dict[str, tuple[str, list[str]] | None] = _STATE["escaped"].pop()
    if marks is not None:
        for name, left in escaped.items():
            marks.setdefault(name, []).append(left)
    _STATE["words"] = saved


def _mark_caller(marks: dict[str, list[tuple[str, list[str]] | None]]) -> None:
    """What judged calls left in the caller's names: each value is the caller's own and every one a call may have
    left (``f(){ x=git; }; f; $x status`` is git), or "computed" where one of them isn't a plain word."""
    words: _Words = _STATE["words"]
    for name, left in marks.items():
        entry = words.get(name)
        for one in left:
            if one is None or one[0] not in ("literal", "sourced"):
                entry = ("computed", [])
            elif entry is None:
                entry = ("literal", list(one[1]))
            elif entry[0] in ("literal", "sourced"):
                entry = ("literal", list(dict.fromkeys([*entry[1], *one[1]])))
            else:
                entry = ("computed", [])
        if entry is not None:
            words[name] = entry
        if _STATE["locals"] and name not in _STATE["locals"][-1]:
            _STATE["escaped"][-1][name] = words.get(name)  # a call inside a call: it reaches the outer caller too


def _note_word(name: str, kind: str, values: list[str]) -> None:
    """Remember what ``name`` is as a command word; a second, different assignment makes it "computed"."""
    if name == _SUBST_NAME:
        return
    known: dict[str, tuple[str, list[str]]] = _STATE["words"]
    old = known.get(name)
    if old is not None and not (old[0] == kind == "literal" and old[1] == values):
        kind, values = "computed", []
    known[name] = (kind, values)
    if _STATE["locals"] and name not in _STATE["locals"][-1]:
        _STATE["escaped"][-1][name] = known[name]  # a function's global: its caller sees it (_leave_body)


def _record_command_words(words: list[str], array: bool, certain: bool = True) -> None:
    """What this segment assigns, for :func:`_word_verdict`: a plain assignment's value, a declarer's (any option,
    `typeset -l` included, makes it "computed"), a ``for`` loop's words, and every other builtin's target
    (``read``, ``mapfile``, ``printf -v``, ``unset``…) as "computed". ``array``: the segment ends ``NAME=`` before a
    ``(``, an array assignment."""
    while words and (words[0] in _KEYWORDS or words[0] in _PREFIX):
        words = words[1:]
    while words and words[-1] in ("}", ")"):
        words = words[:-1]  # zsh's `{ x=cat }`
    if not words:
        return
    if all(_ASSIGN_ANY.match(w) for w in words):
        for k, w in enumerate(words):
            m = _ASSIGN_ANY.match(w)
            assert m is not None
            if array and k == len(words) - 1 and not m[2] and m[3] in ("=", "+="):
                continue  # `cmd=(…)`, `cmd+=(…)`: _record_array notes it from its words
            computed = m[2] or m[3] == "+=" or (array and k == len(words) - 1)
            _note_word(m[1], *(("computed", []) if computed else _value_kind(w[m.end() :])))
        return
    while words and _ASSIGN_ANY.match(words[0]):
        words = words[1:]  # `IFS=: read x`, `FOO=1 typeset x=cat`: the builtin still sets its target
    if not words:
        return
    head, args = _program(words[0]), words[1:]
    if head in _DECLARERS:
        # An option that changes the value (`typeset -l`, `-u`, `-i`, `-n`, zsh's `-L`/`-R`/`-Z`) makes it computed;
        # `-a`, `-A`, `-x`, `-r`, `-g` and `-t` don't.
        options = any(
            a.startswith(("-", "+")) and a not in ("-", "--") and not set(a[1:]) <= set("aAxrgt") for a in args
        )
        # In a function, `local x` (with -x too) and typeset/declare/integer/float without -g or -x (zsh's
        # GLOBAL_EXPORT makes -x global) make x the body's own from here on: a fresh name, shadowing the caller's,
        # that the caller never sees. An assignment before it was to the global (_note_word).
        # Only a declaration that surely runs (``certain``: see _run_escape) does; `if c; then local x; fi`,
        # `false && local x`, `( local x )` may leave x the global.
        flags = "".join(a[1:] for a in args if a.startswith(("-", "+")) and a not in ("-", "--"))
        if (
            certain
            and _STATE["locals"]
            and (
                head == "local" or (head in ("typeset", "declare", "integer", "float") and not (set(flags) & set("gx")))
            )
        ):
            for a in args:
                name = a.split("=", 1)[0].split("[", 1)[0]
                if _PLAIN_NAME.fullmatch(name):
                    _STATE["locals"][-1].add(name)
                    _STATE["words"].pop(name, None)
        for a in args:
            m = _ASSIGN_ANY.match(a)
            if m is not None:
                computed = options or m[2] or m[3] == "+="
                _note_word(m[1], *(("computed", []) if computed else _value_kind(a[m.end() :])))
            elif options and _PLAIN_NAME.fullmatch(a):
                _note_word(a, "computed", [])
        return
    if head == "set" and args[:1] in (["-A"], ["+A"]) and len(args) > 1:
        _note_word(args[1], "computed", [])  # zsh's `set -A x …`: an array
        return
    if head == "for":
        if len(words) < 2 or not _PLAIN_NAME.fullmatch(words[1]):
            return
        names = words[1 : words.index("in")] if "in" in words else [w for w in words[1:] if _PLAIN_NAME.fullmatch(w)]
        if len(names) > 1:  # zsh's `for x y in …`: each takes every other word
            for name in names:
                _note_word(name, "computed", [])
            return
        if words[2:3] != ["in"]:
            _note_word(words[1], LOOP_WORD, [])  # over the arguments
            return
        found = [_value_kind(w) for w in words[3:]]
        if any(k == "computed" for k, _ in found):
            _note_word(words[1], "computed", [])
        elif all(k == "literal" for k, _ in found):
            _note_word(words[1], "literal", [v for _, values in found for v in values])
        else:
            _note_word(words[1], LOOP_WORD, [])
        return
    if head in _NAMERS:
        for target in _targets(head, args):
            name = target.split("=", 1)[0].split("[", 1)[0]
            if _PLAIN_NAME.fullmatch(name):
                _note_word(name, "computed", [])


def _record_array(assigning: str, items: list[str]) -> None:
    """``NAME=(items)`` (the segment ``assigning`` ends ``NAME=``, and ``items`` are the array's words): NAME is
    those words as a command word (``"${cmd[@]}"``, zsh's ``$cmd``) when each is plain, else "computed"."""
    words = _tokens(assigning)
    m = _ASSIGN_ANY.match(words[-1]) if words else None
    if m is None or m[2] or m[3] not in ("=", "+=") or words[-1] != m[0]:
        return
    declared = [w for w in words[:-1] if w not in _KEYWORDS and w not in _PREFIX and not _ASSIGN_ANY.match(w)]
    found = [_value_kind(w) for w in items]
    plain = all(k == "literal" and len(v) == 1 for k, v in found)
    options = any(w.startswith(("-", "+")) for w in declared[1:])
    text = " ".join(v[0] for _, v in found) if plain else ""
    if m[3] == "+=":  # `args+=(…)`: the words so far, then these
        old = _STATE["words"].get(m[1])
        if plain and not declared and old is not None and old[0] == "literal" and len(old[1]) == 1:
            _STATE["words"].pop(m[1])
            _note_word(m[1], "literal", [f"{old[1][0]} {text}".strip()])
        else:
            _note_word(m[1], "computed", [])
    elif plain and not options and (not declared or _program(declared[0]) in _DECLARERS):
        _note_word(m[1], "literal", [text])
    else:
        _note_word(m[1], "computed", [])


def _after_segment(words: list[str]) -> None:
    """What a segment changes about the names that follow it: after ``.``, ``source`` or ``autoload`` the shell
    may hold any variable or function, so every variable is "computed" and every program may be a function
    (_STATE["sourced"]); ``hash c=…``, ``alias c=…``, ``commands[c]=…``, ``functions -c f c`` make c a program
    the gate can't read (_STATE["aliased"])."""
    _record_hashed(words)
    for w in words:
        table = _NAME_TABLES.match(w)
        if table is not None:
            _STATE["aliased"].add(table[1])
    while words and (words[0] in _KEYWORDS or _ASSIGN_ANY.match(words[0])):
        words = words[1:]
    if not words:
        return
    head, args = _program(words[0]), words[1:]
    if head in (".", "source", "autoload"):
        _STATE["sourced"] = True  # every program may now be a function the file defined (SOURCED_WORD)
        for name, (kind, values) in list(_STATE["words"].items()):
            if kind == "literal":
                _STATE["words"][name] = ("sourced", values)  # as it was set, unless the file set it again
    elif head in ("hash", "alias"):
        for a in args:
            m = _ASSIGN_ANY.match(a)
            if m is not None:
                _STATE["aliased"].add(m[1])
    elif head == "functions" and "-c" in args and len(args) >= 2:
        _STATE["aliased"].add(args[-1])


def _maybe_a_function(word: str) -> bool:
    """A command word that names a function or alias the gate never saw defined (see _after_segment)."""
    return word in _STATE["aliased"]


def _consult(kind: str) -> str | None:
    """What the run's gate makes of a COMMAND_WORD_KINDS word: a form to deny it, or None (it is recorded). In the
    definition of a function whose calls are judged, nothing: each records what stays unresolved."""
    if _COMMAND_WORD is None or _STATE["defining"] == "judged":
        return None
    return _COMMAND_WORD(kind)


def _fill_word(word: str) -> list[list[str]]:
    """An argument with the plain values this command set put in (``for a in status 'log -1'``: ``$a`` is
    ``status`` and ``log -1``), once a command word was filled in; any other word as it is."""
    if "$" not in word or "`" in word or "$__scout_" in word:
        return [[word]]
    texts, at = [""], 0
    for m in _WORD_REF.finditer(word):
        texts = [t + word[at : m.start()] for t in texts]
        at = m.end()
        name = m[2] or (m[1] if m[1] is not None and _PLAIN_NAME.fullmatch(m[1]) else None)
        if name is None or name in _PLACES or word[m.end() : m.end() + 1] in ("[", ":"):
            return [[word]]
        kind, values = _STATE["words"].get(name, ("", []))
        if kind not in ("literal", "sourced"):
            return [[word]]
        texts = [t + v for t in texts for v in values]
        if len(texts) > MAX_CHECKED_PATHS:
            return [[word]]
    return [(t + word[at:]).split() for t in texts]


def _filled(words: list[str], start: int) -> list[list[str]]:
    """``words`` with every argument from ``start`` on filled in (see _fill_word), one list per combination."""
    out: list[list[str]] = [words[:start]]
    for word in words[start:]:
        out = [[*done, *more] for done in out for more in _fill_word(word)]
        if len(out) > MAX_CHECKED_PATHS:
            return [words]
    return out


def _resolved_text(segment: str, words: list[str], resolved: list[str]) -> str:
    """``segment`` with its first command word written as the gate filled it in, for the segment it feeds
    (``c=printf; $c '%s\\n' */*/* | while read f``): the rest of its text as it was, globs and quotes kept."""
    i = next((k for k, (a, b) in enumerate(zip(words, resolved, strict=False)) if a != b), None)
    if i is None or words[i] not in segment:
        return segment
    tail = len(words) - i - 1
    replacement = resolved[i : len(resolved) - tail if tail else len(resolved)]
    return segment.replace(words[i], " ".join(shlex.quote(w) for w in replacement), 1)


def _inner_starts(words: list[str], clean: str | None = None) -> list[int]:
    """Where a second command starts inside one segment's words: after a closing brace, zsh's ``always`` or an
    opening brace past the first command (``{ true } always { cat x }``), and, in zsh's short ``for i (1 2) cmd``
    (its list written out by _zsh_groups), at each word after the name, since the list's end is lost. Only a bare
    brace or ``always`` counts: a quoted one is a program's argument (``sed -e '/x/{d' -e '}' f.md``: review of
    #840, round 3), read from ``clean`` (the segment without its redirects) when its words line up."""
    bare = words
    if clean is not None:
        try:
            raw = shlex.split(clean, posix=False)
        except ValueError:
            raw = []
        if len(raw) == len(words):
            bare = raw
    first = next((k for k, w in enumerate(words) if w not in _KEYWORDS), len(words))
    out = {j for j in range(first + 1, len(words)) if bare[j - 1] in ("}", "always", "{") and bare[j] != "}"}
    if words[first : first + 1] == ["for"] and len(words) > first + 2 and words[first + 2] != "in":
        out.update(range(first + 2, min(len(words), first + 18)))
    return sorted(out)[:24]


def _raw_head(segment: str) -> str | None:
    """A segment's first word past keywords as the text spells it: `case`, `esac` and `[[` are keywords only bare."""
    return next((w for w in segment.split() if w not in _KEYWORDS), None)


def _command_word_variants(
    words: list[str], literal: list[str], depth: int = 0
) -> str | list[tuple[list[str], list[str]]]:
    """``words`` (and their ``literal`` twins) once each command word in them is filled in, one pair for each
    value it can take; or the form the first word that can't be is denied as."""
    if len(literal) != len(words):
        literal = words
    for i in _command_word_indexes(words):
        verdict = _word_verdict(words[i], literal[i])
        if verdict is None:
            continue
        if isinstance(verdict, str):
            return verdict
        if depth > MAX_DEPTH:
            return denied_word("too_many")
        out: list[tuple[list[str], list[str]]] = []
        for replaced in verdict:
            plain = [*words[:i], *replaced, *words[i + 1 :]]
            for filled in _filled(plain, i + len(replaced)):
                twin = [*literal[:i], *replaced, *literal[i + 1 :]] if filled == plain else filled
                found = _command_word_variants(filled, twin, depth + 1)
                if isinstance(found, str):
                    return found
                out += found
                if len(out) > MAX_CHECKED_PATHS:
                    return denied_word("too_many")
        return out
    head = next(iter(_command_word_indexes(words)), None)
    if (
        head is not None
        and _STATE["sourced"]
        and "$" not in words[head]
        and "/" not in words[head]
        and words[head] not in _STATE["functions"]
    ):
        form = _consult(SOURCED_WORD)  # it may be a function the sourced file defined
        if form is not None:
            return form
    if head is not None and _maybe_a_function(words[head]):
        unknown = [*words[:head], _UNKNOWN_READER, *words[head + 1 :]]
        return [(words, literal), (unknown, [*literal[:head], _UNKNOWN_READER, *literal[head + 1 :]])]
    return [(words, literal)]


def _brace_end(masked: str, opening: int) -> int | None:
    """Where the brace at ``opening`` closes in ``masked`` (quotes masked), or None."""
    depth = 0
    for k in range(opening, len(masked)):
        if masked[k] == "{":
            depth += 1
        elif masked[k] == "}":
            depth -= 1
            if depth == 0:
                return k
    return None


def _defined_name(command: str, m: re.Match[str]) -> tuple[str | None, bool]:
    """The name a _FUNCTION_DEF match defines, read from ``command`` as the tokenizer reads it: (name, True), or
    (None, True) for zsh's anonymous `() {…}`, or (None, False) when it isn't one name the gate can read."""
    head = re.sub(r"\s*(?:\(\s*\))?\s*\{$", "", command[m.start() : m.end()]).strip()
    head = re.sub(r"^(?:(?:then|do|else)\s+)*", "", head)
    if re.match(r"function(?:\s|$)", head):
        head = head[len("function") :]
    try:
        words = shlex.split(head, posix=True)
    except ValueError:
        return None, False
    if not words:
        return None, m[3] is not None
    if len(words) == 1 and _FUNCTION_NAME.fullmatch(words[0]):
        return words[0], True
    return None, False


def _substitutable(body: str) -> bool:
    """Whether _put_args gives a call's arguments to every positional parameter ``body`` uses: none that sets its
    own (``set -- …``, ``1=cat``, ``argv``), and none it can't put in (``"$@[1]"``, ``${1:-x}``, ``$1:l``)."""
    if _sets_args(body):
        return False
    for m in re.finditer(r"\$\{?[0-9@*#]", body):
        if _DEFAULT_REF.match(body, m.start()):
            continue  # filled by _put_defaults
        ref = _POSITIONAL_REF.match(body, m.start())
        if ref is None or body[ref.end() : ref.end() + 1] in ("[", ":"):
            return False
    return True


def _function_spans(command: str) -> list[tuple[int, int, str | None]]:
    """Each function body ``command`` defines, as (start, end, how it is walked): "judged" for a named function
    called in the command whose positional parameters _put_args can fill (its calls say what it does, so its
    definition records nothing), "recorded" for one never called where the gate can see, or whose arguments it
    can't put in (a call in a trap, a sourced file: its unresolved words are recorded), and None, walked as the
    command's own text, for one zsh calls itself (a hook), an anonymous one, or one whose name the gate can't read
    (``f g () {…}``). A body it can't find (``f() cmd``) is walked as the command's own text too."""
    masked = _mask_quoted(command)
    out: list[tuple[int, int, str | None]] = []
    for m in _FUNCTION_DEF.finditer(masked):
        end = _brace_end(masked, m.end() - 1)
        if end is None:
            continue
        name, _readable = _defined_name(command, m)
        if name is None or _HOOK_FUNCTIONS.fullmatch(name):
            out.append((m.end(), end, None))
            continue
        # A call: the name where a command starts (`f x`, `x && f`, `then f`, `time f`), not a mention (`echo f`).
        word = re.compile(
            rf"(?:^|[;&|\n(){{}}`]|(?<![\w-])(?:then|do|else|elif|time|noglob|nocorrect|!))\s*"
            rf"{re.escape(name)}(?![\w.:@+-])"
        )
        called = any(not (m.start() <= c.end() - len(name) < end) for c in word.finditer(masked))
        out.append((m.end(), end, "judged" if called and _substitutable(command[m.end() : end]) else "recorded"))
    return out


def _scan_functions(command: str) -> None:
    """Remember each named function ``command`` defines with its body, for :func:`_call_escape`."""
    masked = _mask_quoted(command)
    for m in _FUNCTION_DEF.finditer(masked):
        end = _brace_end(masked, m.end() - 1)
        name, _readable = _defined_name(command, m)
        if name is None or end is None:
            continue
        bodies: list[str] = _STATE["functions"].setdefault(name, [])
        if command[m.end() : end] not in bodies:
            bodies.append(command[m.end() : end])
    for m in _NAMES_DEFINED.finditer(masked):
        names = (m[1] or m[3] or "").split()
        if len(names) > 1 or not (m[2] or m[4]):
            _STATE["aliased"].update(names)
    for m in _ASSIGNING_EXPANSION.finditer(command):
        _note_word(m[1], "computed", [])


def _arg_text(arg: str) -> str:
    """One argument as shell text that gives the word back: double-quoted if the shell fills it in (so it still
    does), as is if it globs, else quoted."""
    if "$" in arg or "`" in arg:
        return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if _GLOB_CHARS.search(arg) and not any(c.isspace() for c in arg):
        return arg
    return shlex.quote(arg)


# `${1:-word}`, `${1-word}`, `${1:=word}`, `${1=word}` with a literal word: the argument, or the word without one.
_DEFAULT_REF = re.compile(r"\$\{([1-9])(:?)([-=])([A-Za-z0-9_.,:+%@/-]*)\}")


def _put_defaults(body: str, args: list[str]) -> str:
    """``body`` with each positional default form (_DEFAULT_REF) filled: `N="${1:-4}"` is `N="4"` without an
    argument and the argument with one (review of #840, round 4: an unfilled one was a value the gate can't read)."""

    def one(m: re.Match[str]) -> str:
        n = int(m[1])
        given = args[n - 1] if n <= len(args) else None
        if given is None or (m[2] == ":" and given == ""):
            return m[4]
        return given if _PLAIN_PATH.fullmatch(given) else m[0]

    return _DEFAULT_REF.sub(one, body)


def _put_args(body: str, name: str, args: list[str]) -> str:
    """``body`` with its positional parameters replaced by ``args`` as text (``"$@"`` by every one of them)."""
    body = _put_defaults(body, args)

    def one(m: re.Match[str]) -> str:
        key = m[1] or m[2] or m[3] or m[4]
        if key == "#":
            return str(len(args))
        if key == "0":
            return _arg_text(name)
        if key == "*" and m[0].startswith('"'):
            return _arg_text(" ".join(args))
        if key in ("@", "*"):
            return " ".join(_arg_text(a) for a in args)
        n = int(key)
        return _arg_text(args[n - 1]) if n <= len(args) else "''"

    return _POSITIONAL_REF.sub(one, body)


# A statement a body may start with before its fixed shifts: an assignment (local, declare, typeset, readonly,
# export or plain) with no substitution in it, a `shift [N]`, `:` or a comment.
_PREFIX_STATEMENT = re.compile(
    r"(?:(?:local|declare|typeset|readonly|export)\s+)?(?:-[A-Za-z]+\s+)*[A-Za-z_]\w*=[^;&|<>()`\n]*"
    r"|shift(?:\s+[0-9]+)?|:|#[^\n]*"
    r"|set(?:\s+(?:[-+][A-Za-z]*o\s+[A-Za-z_]+|[-+][A-Za-z]+))+"  # options only (`set -euo pipefail`): no arguments
)


def _fixed_shift(body: str) -> tuple[int, int] | None:
    """Where a body's unconditional shifts at its top end, and how many there are: `local n="$1"; shift` shifts one
    whatever the call, so only that count is walked, with the arguments as they are before it (review of #840,
    round 3: a helper of a few lines walked once per argument count passed the call cap). None when a shift, `set`
    or `argv` is anywhere else, or there is none at the top."""
    masked = _mask_quoted(body)
    at, count = 0, 0
    for m in re.finditer(r"[^;\n]*(?:[;\n]|$)", masked):
        if m.start() >= len(masked):
            break
        statement = masked[m.start() : m.end()].rstrip(";\n").strip()
        if statement and not _PREFIX_STATEMENT.fullmatch(statement):
            break
        if "$" in statement and _SHIFTS.search(statement):
            break
        shifted = re.fullmatch(r"shift(?:\s+([0-9]+))?", statement)
        if shifted is not None:
            count += int(shifted[1] or 1)
        at = m.end()
    if count == 0 or _SHIFTS.search(masked[at:]):
        return None
    return at, count


def _call_escape(name: str, args: list[str], depth: int) -> str | None:
    """A call of a function the command defines: each of its bodies with ``args`` put in, and, where the body may
    shift them (``shift``, ``set``, zsh's ``argv``), with the first few dropped too."""
    results: list[str | None] = []
    # Every call and shift starts from the caller's variables as they are; what they leave is merged after.
    marks: dict[str, list[tuple[str, list[str]] | None]] = {}
    for body in _STATE["functions"][name]:
        own = _sets_args(body)  # `set -- a b; "$@"`: its arguments are its own, not the call's
        fixed = None if own else _fixed_shift(body)
        if fixed is not None:
            shifts: range = range(min(fixed[1], len(args)), min(fixed[1], len(args)) + 1)
        else:
            shifts = range(len(args) + 1) if _SHIFTS.search(body) and not own else range(1)
        for k in shifts:
            _STATE["calls"] += 1
            in_script = bool(_STATE["recording"])
            if in_script:
                _STATE["call_bytes"] = _STATE.get("call_bytes", 0) + len(body)
                if _STATE["calls"] > MAX_SCRIPT_CALLS or _STATE["call_bytes"] > MAX_SCRIPT_CALL_BYTES:
                    return TOO_MANY_IN_SCRIPT
            elif _STATE["calls"] > MAX_CALLS:
                return denied_word("too_many")
            # Each call starts from the command's variables as they are, and what its body assigns stays its own.
            saved, defining = _enter_body(depth + 1), _STATE["defining"]
            # A body that sets its own arguments is walked strictly; one whose positional words _put_args can't
            # fill (`"$@[1]"`) as written, as a definition whose unresolved words are recorded.
            filled = own or _substitutable(body)
            _STATE["defining"] = (defining and not own) or (None if filled else "recorded")
            try:
                text = body
                if filled and not own:
                    text = (
                        _put_args(body[: fixed[0]], name, args) + _put_args(body[fixed[0] :], name, args[k:])
                        if fixed is not None
                        else _put_args(body, name, args[k:])
                    )
                results.append(_run_escape(text, depth + 1, split=False))
            finally:
                _leave_body(saved, marks)
                _STATE["defining"] = defining
    _mark_caller(marks)
    return _merge(results)


def _words_escape(words: list[str], depth: int) -> str | None:
    form = _name_escape(words)
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS):
        if _sets_run_var(words[0]):
            return "env"
        if _GIT_CONFIG_VAR.match(words[0]):
            form = GIT_CONFIG_FORM
        if _XDG_CONFIG_VAR.match(words[0]):
            form = form or XDG_CONFIG_FORM
        words = words[1:]
    found = _command_escape(words, depth) if words else None
    return found if found == "env" else form or found


def _command_escape(words: list[str], depth: int) -> str | None:
    command = words
    while command and _program(command[0]) in _PREFIX:
        command = command[1:]
    if command is not words and command and _ASSIGN.match(command[0]):
        return _words_escape(command, depth)  # `sudo HOME=/a ls`: sudo sets the variables it is given
    found = _plain_escape(command, depth) if command else None
    if found is not None:
        return found
    git = _git_words(words)
    return _git_escape(git) if git is not None else None


def _shell_script(args: list[str], shell: str = "sh") -> str | None:
    """The program a shell is given with ``-c``, alone or in a cluster (``-c``, ``-fc``, ``-lc``, ``-ec``): the first
    word after its options (``-o``/``-O`` take a value), or None."""
    at = _shell_script_at(args, shell)
    return None if at is None else args[at]


def _bound_script(args: list[str], shell: str = "sh") -> str | None:
    """A shell's ``-c`` program as it runs: the words after it are its ``$0``, ``$1``… (``sh -c 'cp x "$1"' _
    FILE`` writes FILE), put in where :func:`_put_args` can."""
    at = _shell_script_at(args, shell)
    if at is None:
        return None
    return _bind_script(_dq_unescape(args[at]), args[at + 1 :])


# A script's `shift` (`shift`, `shift 2`): it moves its arguments, so each may become `$1`.
_SHIFT_WORD = re.compile(r"(?<![\w$-])shift(?![\w-])")
# A positional parameter in any form, with the `\$`s before it an `eval` would expand (`\$$#` is `$2` there).
_ANY_POSITIONAL = re.compile(r"(?:\\\$)*\$(?:\{[0-9@*#][^}]*\}|[0-9@*#](?:\[[^\]]*\])?)")


def _bind_script(script: str, rest: list[str]) -> str:
    """A shell script given ``rest`` as its ``$0``, ``$1``…: put in where :func:`_put_args` can, once for each
    number of arguments a ``shift`` may drop (each a command of its own); where the script sets its own (``set
    --``, ``argv=``), uses forms _put_args can't fill (``$@[1]``, ``${1:-x}``), or counts them in an ``eval``
    (``eval "cp x \\$$#"``), its positional parameters are input the gate can't see. ``set -e``, ``set -o
    pipefail`` and the like set options, not arguments."""
    if not rest:
        return script
    in_eval = re.search(r"(?<![\w$-])eval(?![\w-])", script) is not None and "$#" in script
    masked = _mask_quoted(script)
    # A function's body: its positional parameters are its call's (`f(){ cp x "$1"; }; f "$2"`), which a call puts
    # in (:func:`_call_escape`), not the script's. A body the gate can't find (`f() (…)`): they are unknown.
    bodies: list[tuple[int, int]] = []
    for m in _FUNCTION_DEF.finditer(masked):
        end = _brace_end(masked, m.end() - 1)
        if end is not None:
            bodies.append((m.end(), end))
    unfound = len(re.findall(r"\(\s*\)", masked)) > len(bodies)
    starts, ends = [0, *(e for _, e in bodies)], [*(b for b, _ in bodies), len(script)]
    outside = "".join(script[a:b] for a, b in zip(starts, ends, strict=True))
    # A command word the shell computes (`c=set; $c -- "$2"`, `"$c"`, `${c}`, `$(…)`) may be `set` or `shift`:
    # the arguments are then unknown (review of #855, round 4).
    # zsh's `$argv` is the arguments too, in forms _put_args doesn't fill.
    computed = _COMPUTED_WORD.search(outside) or _ARGV.search(outside) or _ARGS_ARRAY.search(outside)
    if in_eval or unfound or not _substitutable(outside) or computed:
        return _unseen_positionals(script)
    name, args = rest[0], rest[1:]
    moves = _SHIFT_WORD.search(outside) or _SHIFT_WORD.search(_unquoted(outside))  # `sh""ift` is shift too

    def put(given: list[str]) -> str:
        pieces, last = [], 0
        for start, end in bodies:
            pieces += [_put_args(script[last:start], name, given), script[start:end]]
            last = end
        return "".join([*pieces, _put_args(script[last:], name, given)])

    shifts = range(len(args) + 1) if moves else range(1)
    return "\n".join(put(args[k:]) for k in shifts)


# A command word that is an expansion, where a command starts (past its assignments).
_COMPUTED_WORD = re.compile(
    r"(?:^|[;&|\n(){}]|(?<![\w-])(?:then|do|else|elif|!|builtin|command|exec))\s*"
    r"(?:[A-Za-z_]\w*=\S*\s+)*[\"']?\$(?:\{?[A-Za-z_]|\()"
)
# zsh's `$argv`, `${argv[2]}`, `$argv[1,2]`: the arguments as an array.
_ARGV = re.compile(r"\$\{(?:\([^)]*\))?argv\b[^}]*\}|\$argv\b(?:\[[^\]]*\])?")
# An array the script builds from its arguments (`a=("$@")`): its every-element forms spread them too.
_ARGS_ARRAY = re.compile(r"(?<![\w$])[A-Za-z_]\w*\+?=\([^)]*\$(?:\{?[@*0-9]|\{?argv)")
_ARRAY_ALL = re.compile(r"\$\{[A-Za-z_]\w*\[[@*]\]\}")


def _unseen_positionals(script: str) -> str:
    """``script`` with each positional parameter as input the gate can't see. One that can spread into several
    words (``"$@"``, ``${@: -2}``, ``$*``, zsh's ``$argv``) is two of them, each a word of its own even inside
    double quotes, so a ``cp`` given them still has a destination (``find a ~/.zshrc -exec bash -c 'cp
    "${@: -2}"' _ {} +``: review of #855, round 4)."""
    spans = _quoted_spans(script)

    def one(m: re.Match[str]) -> str:
        text = m[0].lstrip("\\")
        spread = text.startswith(("$@", "$*", "${@", "${*", "${#@", "${#*")) or _ARGV.fullmatch(text)
        if not (spread or _ARRAY_ALL.fullmatch(text)):
            return UNSEEN_INPUT
        quoted = any(a < m.start() < b and script[a] == '"' for a, b in spans)
        return f'{UNSEEN_INPUT}" "{UNSEEN_INPUT}' if quoted else f"{UNSEEN_INPUT} {UNSEEN_INPUT}"

    # An array built from the arguments (`a=("$@"); cp "${a[@]}"`): its every-element forms spread them too
    # (review of #855, round 5).
    arrays = f"|{_ARRAY_ALL.pattern}" if _ARGS_ARRAY.search(script) else ""
    return re.sub(f"{_ANY_POSITIONAL.pattern}|{_ARGV.pattern}{arrays}", one, script)


def _unquoted(body: str) -> str:
    """``body`` with its quotes, and the backslashes before letters, gone: a command word the shell reads as
    ``shift`` or ``set`` once they are (``sh""ift``, ``s\\hift``, ``'set'``: review of #855, round 3)."""
    return re.sub(r"[\"']|\\(?=\w)", "", body)


# A `set` command: what follows it, to its command's end.
_SET_COMMAND = re.compile(r"(?<![\w$-])set(?![\w-])([^;&|\n)]*)")


def _sets_args(body: str) -> bool:
    """Whether ``body`` sets its own positional parameters: zsh's ``argv`` or ``1=x``, or a ``set`` given any word
    past its options (``set -e -- "$2"``, ``set -eu x``, ``set -o errexit -- x``, ``set +e -- x``: review of #855,
    round 3), its command words read with their quotes gone (``se""t -- x``). ``set -e`` and ``set -o pipefail``
    set options only."""
    for text in dict.fromkeys([body, _unquoted(body)]):
        if _SETS_ARGS.search(text):
            return True
        for m in _SET_COMMAND.finditer(text):
            words, values = m[1].split(), 0
            for word in words:
                if values:
                    values -= 1
                elif re.fullmatch(r"[-+][A-Za-z]+", word):
                    values = word.count("o")  # `-o NAME`, `-eo pipefail`
                else:
                    return True  # `--`, `-`, or an argument
    return False


def _shell_script_at(args: list[str], shell: str = "sh") -> int | None:
    """Where in ``args`` the program a shell is given with ``-c`` is (see :func:`_shell_script`), or None."""
    given, i, values = False, 0, 0
    while i < len(args):
        a = args[i]
        if values:  # `-eo pipefail`, `-co errexit`, `-cO extglob`: each o/O in a cluster takes the next word
            values -= 1
            i += 1
            continue
        if a == "--":
            i += 1
            break
        if a in ("--rcfile", "--init-file", "--emulate"):
            i += 2
            continue
        if a.startswith("--"):
            i += 1  # `--norc`, `--login`, `--emulate=sh`
            continue
        if a.startswith(("-", "+")) and len(a) > 1:
            given = given or "c" in a[1:]
            values = sum(ch in ("o" if shell == "zsh" else "oO") for ch in a[1:])  # zsh's -O takes none
            i += 1
            continue
        break
    return i if given and i < len(args) else None


def _emulate_code(args: list[str]) -> str | None:
    """The code zsh's ``emulate [-lLR] [shell] [-o option …] -c '<code>'`` runs: the word after ``-c`` (alone or in
    a cluster), else None. It is a command, never data (PR #840's security review)."""
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-o", "+o"):
            i += 2
            continue
        if a.startswith("-") and not a.startswith("--") and "c" in a[1:]:
            i += 1
            if i < len(args) and args[i] in ("--", "-"):
                i += 1  # `emulate sh -c -- 'code'`: the end of options, then the code (review of #879)
            return args[i] if i < len(args) else None
        i += 1
    return None


# What in an eval's text may move the shell it runs in: a `cd`, `pushd` or `popd`, or a sourced script.
_EVAL_MOVES = re.compile(r"(?<![\w./-])(?:cd|pushd|popd|source|\.)(?=[ \t])")


def _dq_unescape(text: str) -> str:
    """A word as a double-quoted string hands it over: ``\\$``, ``\\```, ``\\\\`` and ``\\"`` lose their backslash,
    which the tokenizer keeps (``eval "\\$x kb"`` runs ``$x kb``). A single-quoted word keeps them: this
    over-reads it."""
    return re.sub(r'\\([$`\\"])', r"\1", text)


def _plain_escape(words: list[str], depth: int) -> str | None:
    name, args = _program(words[0]), words[1:]
    if name in ("genv", "gnohup"):
        name = name[1:]  # Homebrew's GNU env and nohup
    if name == "env":
        verdict, rest = _env_escape(args)
        if verdict or not rest:
            return verdict
        # The program `env -S '…'` splits out of its string is a command word the walk never saw.
        variants = _command_word_variants(rest, rest)
        if isinstance(variants, str):
            return variants
        return _merge([_words_escape(words, depth) for words, _ in variants])
    if name == "unset":
        return "env" if any(a in RUN_VARS for a in args) else None
    if name in ("export", "declare", "typeset", "local", "readonly"):
        unexport = any(a in ("-n", "+x") or (a.startswith("+") and "x" in a) for a in args)
        if any(_sets_run_var(a) or (unexport and a in RUN_VARS) for a in args):
            return "env"
        if any(_GIT_CONFIG_VAR.match(a) for a in args):
            return GIT_CONFIG_FORM
        return XDG_CONFIG_FORM if any(_XDG_CONFIG_VAR.match(a) for a in args) else None
    if name in _DETACH:
        return "detach"
    if _delegate_write(name, args):
        return DELEGATE_FORM
    if _lab_owner_verb(name, args):
        return LAB_OWNER_FORM
    if _engine_owner(name, args):
        return ENGINE_OWNER_FORM
    script = _bound_script(args, name) if name in _SHELLS else None
    if script is not None or name == "eval":
        # A program handed over as text: a substitution as ITS program (`eval "$(…)"`, `sh -c "$(…)"`) is text the
        # gate never sees, and stands in a run-written script too (_run_escape).
        _STATE["handed"] = _STATE.get("handed", 0) + 1
        program = script if script is not None else _dq_unescape(" ".join(args))
        # eval parses its words again: a variable's known value is shell text (`c='sh x.sh; echo … >> x.sh'; eval
        # "$c"` runs and writes the script: review of #840, round 2), not one command's words.
        texts = [program]
        if script is None and _dynamic(program):
            filled = [_unshield(t) for t in _substitute(program.strip())]
            texts = [t for t in filled if not _dynamic(t)] or texts
            texts = texts if texts == [program] else [*texts, program]
        try:
            return _merge([_run_escape(text, depth + 1) for text in texts])
        finally:
            _STATE["handed"] -= 1
            if script is None and _EVAL_MOVES.search(program):
                # eval runs in this shell: a `cd`, or a sourced script, in its text moves the commands after it to
                # a folder the gate doesn't follow (review of #840, round 10)
                _STATE["sourced_cwd"] = (depth, _UNKNOWN_CWD, True)
                if re.search(r"\b(?:pushd|popd)\b", program):
                    _STATE["dirs_unknown"] = True
    if name == "emulate":
        code = _emulate_code(args)
        if code is not None:
            return _run_escape(_dq_unescape(code), depth + 1)
    if name == "trap":
        rest = args[1:] if args[:1] == ["--"] else args
        if len(rest) >= 2 and rest[0] and not rest[0].startswith("-"):
            return _run_escape(_dq_unescape(rest[0]), depth + 1)  # `trap 'cmd' EXIT` runs cmd later
    return None


def extend_deadline(seconds: float) -> None:
    """Move the walk's deadline on by ``seconds``: time the gate spent on a check's set-up (the protected roots it
    builds once per process), not on the command."""
    if _STATE.get("deadline") is not None:
        _STATE["deadline"] += seconds


def run_escape(
    command: str,
    *,
    depth: int = 0,
    protect: Callable[[str, WriteKind], str | None] | None = None,
    secret: Callable[[str, bool], str | None] | None = None,
    kb_read: Callable[[str, str], str | None] | None = None,
    git_read: Callable[[GitRead, str], str | None] | None = None,
    embedded: list[str] | None = None,
    home: str | None = None,
    command_word: Callable[[str], str | None] | None = None,
    run_path: str | None = None,
    script: Callable[[str, str], list[Script] | None] | None = None,
    folder: Callable[[str], bool | None] | None = None,
    session_cwd: str | None = None,
    place: Callable[[str], str | None] | None = None,
    makes: Callable[[str, bool], bool | None] | None = None,
) -> str | None:
    """Whether a run's shell command gets around the commit hook's checks: "env" (changes SCOUT_MODE/SCOUT_READER
    or clears the environment), "detach" (backgrounds or hands work to another process), else the name of the form
    that skips or redirects the hooks (``--no-verify``, ``-c core.hooksPath``, ``commit-tree``, ``.git/hooks``, #607),
    else None. "env" wins, then a named form, then "detach".

    Only the forms that write count: reading ``$SCOUT_MODE``, ``printenv``, a mention in a commit message or a
    search, ``git log -n 5``, ``git config --get``, ``cat .git/hooks/pre-commit``, ``2>&1``, and anything in a quoted
    argument or a here-document's body (a Telegram wrap's ``&amp;``) all pass. Only the top-level command is read,
    so what ``scripts/git-safe-commit.sh`` or ``scoutctl`` run inside themselves is never in question; a command
    substitution's command (``$( … )``, backticks, ``<( … )``) is read as a command of its own, quoted or not.

    ``protect`` (a run's gate) judges each path the command writes, removes or links; with it, a written path the
    gate can't work out (a substitution, an unknown variable) is judged unresolved, and an inline program
    (``python3 -c``, a here-document fed to ``python3 -``) that writes files is judged by the paths and protected
    names it spells. ``secret`` judges each path it names for a read of Scout's secrets, and (its second argument
    True) each folder a read takes in whole (``grep -r``, an archive's input). ``kb_read`` judges each
    file a reading command reads (``cat``, ``ls``, ``grep``…, input redirects) by the path the shell hands it,
    returning :data:`KB_READ` or :data:`UNRESOLVED_READ` (see :func:`_kb_read`). ``git_read`` (with ``kb_read``)
    judges what each git call reads, given as a :class:`scout.kb.git_read.GitRead` and the folder it runs in
    (see :func:`_git_read`), returning the same. The commands git runs for the call (:func:`_git_programs`) are
    added to ``embedded``, each with a ``cd`` to git's folder, for the caller to judge as commands of their own.
    ``home`` (the run's HOME) places the engine-change flow's folders (:func:`_engine_kind`). ``session_cwd`` (the
    folder the command runs in) places the links it makes, so a later write spelled absolute or relative matches
    them alike (:func:`_link_key`), and ``place`` (the gate's own reading of a path: its variables and ``~`` filled
    in from the run's environment, None for one it can't work out) reads them as ``protect`` will. ``command_word``
    decides a command word of one of COMMAND_WORD_KINDS (a form to deny it, or None); every command word the gate
    can't work out otherwise is denied as :func:`denied_word` says. ``script`` finds the files a script word names
    (``sh x.sh``, ``./x.sh``, ``source x.sh``): each one's text is judged as part of the command
    (:func:`_script_escape`), so #817's text scans (``_STATE["texts"]``) read it too, and a script the gate can't
    read is :data:`SCRIPT_FORM`.
    ``folder`` says whether the folder a ``cd``
    names is there (None: a path it can't work out): with it, what follows a ``cd`` the shell may refuse is judged
    from each folder the shell may be in (see :func:`_cd_folders`); ``makes`` (a path, and whether ``-p``) says
    whether ``mkdir`` would leave a folder there, so a ``cd`` into a folder the command made lands.
    """
    global _PROTECT, _SECRET, _KB_READ, _GIT_READ, _EMBEDDED, _COMMAND_WORD, _SCRIPT, _FOLDER
    outer = depth == 0
    if outer:
        _PROTECT, _SECRET, _KB_READ, _GIT_READ, _EMBEDDED, _COMMAND_WORD, _SCRIPT, _FOLDER = (
            protect, secret, kb_read, git_read, embedded, command_word, script, folder
        )  # fmt: skip
        if script is not None:  # in the vault's own scripts, a KB read is recorded (_record)
            _KB_READ = _recorder(kb_read) if kb_read is not None else None
            _GIT_READ = _git_recorder(git_read) if git_read is not None else None
        _STATE.update(
            checked=0,
            secrets=0,
            reads=0,
            literal=0,
            vars={},
            bodies=[],
            unparsed=False,
            capped=False,
            parsing=False,
            fs_changed="",
            made=[],
            gone=[],
            makes=makes,
            mktemp_nonce=secrets.token_hex(8),
            mktemps=set(),
            mktemp_calls=0,
            links=[],
            made_links=[],
            opaque_trees=[],
            link_refusal=None,
            place=place,
            made_folds=[],
            made_set=set(),
            made_ops=set(),
            link_steps=MAX_LINK_STEPS,
            link_spellings=[],
            opaque_spellings=[],
            opaque_first=[],
            scanned={},
            scan_left=MAX_SCANNED_ENTRIES,
            fold_cache={},
            reorders=False,
            no_cache=False,
            path_words_off=0,
            path_facts=None,
            cdpath=False,
            exported=set(),
            expanded=set(),
            lists=[],
            # each segment judged so far, for _bare_run: (its command's name, or TRUSTED_SCRIPT for a script of Scout's
            # own; where it writes, resolved; whether it sets the environment Python reads)
            prior=[],
            trusted_now=False,
            vault_now=False,
            planted=[],  # folders a command made unknown (planted_links): a read below one later is denied
            planted_next={},  # by depth, made unknown by the segment being judged: unknown from the next one on
            planted_moved={},  # by depth, the segment's mv/ln sources at a planted folder's top: the target inherits
            depth_now=0,
            command=command,  # as written: a program the shell builds is judged by it (_other_targets)
            git_env=False,
            texts=[],
            procsubs=[],
            glob_options=None,
            home=home,
            session_cwd=session_cwd,
            run_path=run_path or "",
            engine_clones=[],
        )
        _STATE.update(
            words={},
            functions={},
            calls=0,
            literals=0,
            defining=False,
            aliased=set(),
            sourced=False,
            locals=[],
            escaped=[],
            body_depths=[],
            hashed={},
            found=[],
        )
        _STATE.update(
            script_cache={},
            scripts=0,
            script_bytes=0,
            call_bytes=0,
            handed=0,
            sourced_cwd=None,
            dirs_unknown=False,
            late=False,
            deadline=time.monotonic() + DEADLINE_S if script is not None else None,
        )
        _reset_script_writes()
        RESOLVED.clear()
        RECORDED_SCRIPTS.clear()
        RECORDED_RUN_SCRIPTS.clear()
        RECORDED_KB_READS.clear()
        RECORDED_REWRITABLE.clear()
        RESOLVED_WHY.clear()
        DENIED_IN.clear()
        CACHED_CATEGORIES.clear()
        CACHED_TRACKED[0] = 0
    try:
        found = _run_escape(command, depth)
        if found is None and outer:
            found = _script_writes_escape()
        if found is None and outer:
            # zsh joins `\<newline>` (`ca\<NL>t …` is cat): judge the joined command too. The written one stays
            # judged first, since a join inside a comment or a quoted here-document would hide what follows.
            from scout.kb import raw_read

            joined = raw_read.join_continuations(command)
            if joined != command:
                _STATE.update(planted=[], planted_next={}, planted_moved={})  # each walk finds its own, in order
                _STATE.update(made=[], gone=[], mktemps=set(), mktemp_calls=0)
                _reset_script_writes()
                found = _run_escape(joined, depth) or _script_writes_escape()
            if found is None and (_STATE["made_links"] or _STATE["opaque_trees"]):
                # A link made later in the command may be written through earlier: a loop's next pass (`for …; do
                # tar -C s; ln -s repo s; done`), a function defined before it. Walk it again with every link known,
                # each per-walk cap counted afresh. An extract's folders refuse the writes after it in the text
                # (`ln -s r s && tar -C s` is the link's own folder), so they are gathered again in order; in a
                # command that runs part of itself again or later (a loop, a trap), the first walk's refuse the
                # writes before them too (review of #856, G-c).
                repeats = _REPEATS.search(command) or _STATE["reorders"]
                first = list(_STATE["opaque_trees"]) if repeats else []
                _STATE.update(
                    checked=0,
                    secrets=0,
                    reads=0,
                    literal=0,
                    opaque_trees=[],
                    opaque_first=first,
                    made=[],
                    gone=[],
                    mktemps=set(),
                    mktemp_calls=0,
                )
                # The folders it made unknown (_plants) too: in order, but in one that runs again, from the start.
                _STATE.update(planted=list(_STATE["planted"]) if repeats else [], planted_next={}, planted_moved={})
                _reset_script_writes()  # and a fresh script budget: the same scripts are walked again
                _STATE.update(scripts=0, script_bytes=0)
                found = _run_escape(command, depth) or _script_writes_escape()
            if found is None and _cache_spoiled():
                # A kept verdict stood for a script whose files this command writes, links or hands a program the
                # gate can't follow, in any order (`echo … >> scripts/lib.sh; bash scripts/uses-lib.sh`): walked
                # again, live (review of #840, round 5).
                _STATE.update(checked=0, secrets=0, reads=0, literal=0, made=[], gone=[], mktemps=set(), mktemp_calls=0)
                _STATE.update(planted=[], planted_next={}, planted_moved={}, no_cache=True)
                _reset_script_writes()
                _STATE.update(scripts=0, script_bytes=0)
                found = _run_escape(command, depth) or _script_writes_escape()
        # Fail closed where the walk had to guess: an unclosed quote or a zsh group it can't rewrite (a run's
        # read), or a variable with more values than are checked (a read or a write).
        guessed = (_STATE["unparsed"] and kb_read is not None) or (
            _STATE["capped"] and (kb_read is not None or protect is not None)
        )
        # A command word judged from a guessed parse is a guess too (a zsh group split at its `|`).
        if found is not None:
            found = found.removeprefix(_KEEP)
        if outer and guessed and (found is None or found.startswith(COMMAND_WORD_FORM)):
            from scout.kb.hook_paths import TOO_MANY

            return TOO_MANY
        return found
    finally:
        if outer:
            _PROTECT = _SECRET = _KB_READ = _GIT_READ = _EMBEDDED = _COMMAND_WORD = _SCRIPT = _FOLDER = None


def _expanding_bodies(text: str, depth: int) -> list[str | None]:
    """The verdicts on the substitutions of each unquoted here-document whose marker ``text`` names, judged once
    each: where its command runs, so they see the variables set before it (``X=kn; cat <<EOF`` then
    ``$(cat ${X}owledge-base/a.md)``)."""
    out: list[str | None] = []
    bodies: list[tuple[str, bool]] = _STATE["bodies"]
    for m in _HD_MARK.finditer(text):
        number = int(m[1])
        if number in _STATE["expanded"] or number >= len(bodies):
            continue
        _STATE["expanded"].add(number)
        body, expands = bodies[number]
        if expands:  # quotes there are text
            out += [_run_escape(body[a:b], depth + 1) for _s, _e, a, b in _substitutions(body, quotes=False)]
    return out


# `$(cat <<'EOF'` with a one-line body: it prints that line. Only a plain path's characters, so it can stand in the
# command's text as it is (no glob, `~`, `$`, space or quote).
_HEREDOC_CAT = re.compile(r"^\s*cat\s+<<-?__scout_hd_(\d+)__\s*$")
_PLAIN_PATH = re.compile(r"[A-Za-z0-9_./@%+=:,-]+")


# The engine-change flow's two substitutions, as phases/core/git-setup.md spells them: the engine checkout's folder
# (from ~/.local/state/scout/engine.json) and its origin's URL, with Scout's remote as the fallback. The gate works
# out what each prints itself, so a clone's source can be checked as Scout's remote (review of #817, round 6).
_ENGINE_ROOT_BODY = (
    "python3 -I -c 'import json,os;print(json.load(open(os.path.expanduser("
    '"~/.local/state/scout/engine.json")))["engine_root"])\''
)
_ORIGIN_URL_BODY = re.compile(
    r'git -C (?:"(\$\{?ROOT\}?)"|(\$\{?ROOT\}?)|(/[A-Za-z0-9_./@%+=:,-]+)) remote get-url origin'
    r"(?: 2>/dev/null)?(?: \|\| echo (\S+))?"
)


def _engine_root() -> str | None:
    """The engine checkout's folder, as ~/.local/state/scout/engine.json names it, else None."""
    import json

    home = _STATE["home"]
    if not home:
        return None
    try:
        root = json.loads((Path(home) / ".local/state/scout/engine.json").read_text(encoding="utf-8"))["engine_root"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return root if isinstance(root, str) and root.startswith("/") and _PLAIN_PATH.fullmatch(root) else None


def _engine_output(body: str) -> str | None:
    """What one of the engine-change flow's substitutions prints, where the gate can be sure, else None: the engine
    folder, or Scout's remote URL (its origin, when that is Scout's; the fallback, when it has none). ``$ROOT``
    counts only when the command sets it once, from the engine folder's substitution."""
    from scout.kb import git_allow, git_read

    text = body.strip()
    if text == _ENGINE_ROOT_BODY:
        return _engine_root()
    m = _ORIGIN_URL_BODY.fullmatch(text)
    if m is None:
        return None
    if m[3]:
        return None  # only the engine checkout's own origin (review of #817, round 7: a folder of the run's)
    command = _STATE["command"]
    sets = re.findall(r"(?<![\w${])ROOT(?!\w)", command)
    ok = len(sets) == 1 and re.search(r'(?<![\w$])ROOT="?\$\(' + re.escape(_ENGINE_ROOT_BODY) + r"\)", command)
    root = _engine_root() if ok else None
    if root is None:
        return None
    fallback = m[4] if m[4] in git_allow.SCOUT_REMOTES else None
    repo = git_read.find_repo(Path(root), None, None)
    if repo is None:
        return fallback  # `git -C` fails: the fallback is printed
    entries = git_read.read_config(repo[1] / "config")
    if entries is None or any(k.startswith("url.") for k, _ in entries):
        return None  # a URL rewrite may send Scout's URL elsewhere
    urls = [v for k, v in entries if k == "remote.origin.url"]
    if not urls:
        return fallback
    return urls[-1] if urls[-1] in git_allow.SCOUT_REMOTES else None


def _known_output(body: str) -> str | None:
    """What a substitution prints, where the gate can know it: ``$(mktemp …)`` is a new file in the template's
    folder (``-p DIR``, else the temp folder), ``$(cat <<'EOF'`` the line its here-document holds. Anything else
    is unknown (None)."""
    engine = _engine_output(body)
    if engine is not None:
        return engine
    cat = _HEREDOC_CAT.match(body)
    if cat is not None and int(cat[1]) < len(_STATE["bodies"]):
        text, _expands = _STATE["bodies"][int(cat[1])]
        line = text.removesuffix("\n")
        return line if _PLAIN_PATH.fullmatch(line) else None
    if _dynamic(body):
        return None
    words = _tokens(body)
    if not words or _program(words[0]) != "mktemp":
        return None
    folder, template, i, flags = "/tmp", None, 1, ""
    while i < len(words):
        a = words[i]
        if a == "--directory" or re.fullmatch(r"-[A-Za-z]+", a):
            flags += "d" if a == "--directory" else a[1:]
        if a == "--dry-run":
            flags += "u"
        if a in ("-p", "--tmpdir") and i + 1 < len(words):
            folder, i = words[i + 1], i + 2
            continue
        if a.startswith("--tmpdir="):
            folder = a.split("=", 1)[1]
        elif a == "-t" and i + 1 < len(words):
            i += 1  # BSD: a prefix in the temp folder
        elif not a.startswith("-") and template is None:
            template = a
        i += 1
    if template is not None and "/" in template:
        folder = os.path.dirname(template)
    if not folder or " " in folder:
        return None
    # The mark carries this walk's own nonce, so no word the command spells can pass for it (review of #878).
    # Each call is its own path (its count in the walk), so one `mktemp -d` vouches for no other call.
    _STATE["mktemp_calls"] += 1
    made = f"{folder.rstrip('/') or '/'}/{MKTEMP_MARK}{_STATE['mktemp_nonce']}-{_STATE['mktemp_calls']}mktemp-XXXXXX"
    if "d" in flags and "u" not in flags and _makes(f"{folder.rstrip('/') or '/'}/mktemp-XXXXXX", False):
        _STATE["mktemps"].add(posixpath.normpath(made))  # a folder `mktemp -d` surely makes: `cd` lands there
    return made


def _merge(results: list[str | None], detach: bool = False) -> str | None:
    if "env" in results:
        return "env"
    form = next((r for r in results if r is not None and r != "detach"), None)
    return form or ("detach" if detach or "detach" in results else None)


def _run_escape(command: str, depth: int, *, split: bool = True, arith: bool = False) -> str | None:
    # Whether the segment being judged has the one computed command word a run-written script may have (`cmdv_ok`,
    # read by _recordable): a nested walk (a substitution's body, a function's) sets its own and gives it back.
    saved = _STATE.get("cmdv_ok", False)
    try:
        return _walk(command, depth, split=split, arith=arith)
    finally:
        _STATE["cmdv_ok"] = saved


def _walk(command: str, depth: int, *, split: bool = True, arith: bool = False) -> str | None:
    _STATE["texts"].append(command)  # each command the walk reads, nested ones too (_scanned_texts)
    if depth > MAX_DEPTH:
        from scout.kb.hook_paths import TOO_MANY

        return TOO_MANY if _PROTECT is not None else None
    bodies: list[tuple[str, bool]] = []
    if split:
        command, bodies = _split_heredocs(command, start=len(_STATE["bodies"]))
        _STATE["bodies"].extend(bodies)
    # Comments first, each to its raw newline (a backslash in one continues nothing: `true # \\<NL>cat x` runs
    # cat), then the line continuations, as zsh's lexer reads them.
    command = _strip_comments(_ansi_c(command)).replace("\\\n", " ")
    if _SCRIPT is not None and not _STATE.get("repeats"):
        _STATE["repeats"] = bool(_SCRIPT_REPEATS.search(_mask_quoted(command)))
    _scan_functions(command)
    if _KB_READ is not None:
        command = _zsh_groups(_zsh_numbers(command))
    # Every verdict with where it sits in the command, so the first form in the text names the deny
    # (`c=$(git commit-tree …) && git update-ref …` is commit-tree; `git update-ref HEAD "$(git commit-tree …)"`
    # is update-ref).
    results: list[tuple[int, str | None]] = []
    if _KB_READ is not None:
        results.append((len(command), _search_path_escape(command)))
    # Each substitution's command on its own, and a placeholder in its place (see SUBST): `> $(printf .claude)/x`.
    # Each body is judged when the walk below gets to it, so it sees the variables set before it
    # (`f=docs/a.md && echo "$(wc -c < $f)"`, `for f in a b; do n=$(grep -c x "$f"); done`).
    spans = _substitutions(command)
    pending: list[tuple[int, str, bool]] = []
    located_at: list[tuple[int, str]] = []  # where a `$(command -v NAME)` was put in as NAME, and the NAME
    unknown_at: list[tuple[int, str]] = []  # each substitution left as SUBST, with its text as written
    taken: list[tuple[int, str]] = []  # every body with where its placeholder sits, kept after it is judged
    rebuilt, at, shift = [], 0, 0
    for start, end, a, b in spans:
        # A process substitution becomes the pipe the shell hands over (its own command is judged too).
        body = command[a:b]
        if command[start] in "<>":
            _STATE["reorders"] = True  # a process substitution runs beside the command, in no set order
            known: str | None = "/dev/fd/63"
            if command[start] == "<":
                _STATE["procsubs"].append(body)  # what a sender reading /dev/fd/63 gets (_sender_stdin_read)
        else:
            known = _known_output(body) or _one_name_output(body)
            named = None if known else _command_v_output(body)
            if named is not None:
                located_at.append((start - shift, named))
            known = known or named or _dirname_output(body) or (_lister_output(body) if _KB_READ else None)
        if known is None:
            unknown_at.append((start - shift, command[start:end]))
        rebuilt += [command[at:start], known or SUBST]
        pending.append((start - shift, body, command.startswith("$((", start)))  # `$(( … ))` is arithmetic
        taken.append((start - shift, body))
        shift += (end - start) - len(known or SUBST)
        at = end
    command = "".join([*rebuilt, command[at:]])

    def judge_bodies(before: int) -> None:
        while pending and pending[0][0] < before:
            at_, body_, arith_ = pending.pop(0)
            results.append((at_, _run_escape(body_, depth + 1, split=False, arith=arith_)))

    own = range(len(_STATE["bodies"]) - len(bodies), len(_STATE["bodies"]))  # this level's here-documents
    # Both readings of `$$'` (see _quoted_spans): a background under either one is a background.
    detach = any(_backgrounds(_mask_quoted(command, even_dollars_escape=way)) for way in (False, True))
    cwd = ""  # follows each `cd`, so `cd .git/hooks && rm pre-commit` reads as the path it writes
    oldpwd: str | None = None  # the folder before the last `cd` (`$OLDPWD`, `~-`): unknown until one
    # The other folders the shell may be in, after a `cd` it may have refused (see _cd_folders): each with its
    # `$OLDPWD` and, for one left by `cd x &&`, the (subshell, compound, brace) depth it waits at: what follows the
    # `&&` runs only when the `cd` worked, so that folder counts from the next `;`, newline, `||` or `&` there.
    maybe: list[tuple[str, str | None, tuple[int, int, int] | None]] = []
    seen: list[str] = []  # every folder the command's shell has been in
    stack: list[str] = []  # the folders `pushd` left
    previous: str | None = None
    position = 0
    segments = _segments_with_ops(command)
    in_case, patterns, arith_depth, in_test = 0, False, 0, False
    # Where a segment surely runs when its body does: not in a subshell, an if/case branch or a loop, nor after
    # `&&`/`||`, nor in a pipeline but its last element (_record_command_words' `certain`).
    paren_depth, compound = 0, 0
    brace_depth = 0  # `{ … }` groups, so a pipeline into one doesn't end at its `;`
    piped_at: tuple[int, int] | None = None  # the paren and brace depths of the pipe this segment's pipeline has
    # The bodies of the functions this command defines (see _function_spans): walked as definitions, where `$1` is
    # the arguments of calls judged on their own, and whose assignments are the body's, not the command's.
    function_bodies = _function_spans(command)
    outer_defining = _STATE["defining"]
    in_body: tuple[int, int, str | None] | None = None
    saved_words: dict[str, tuple[str, list[str]]] | None = None
    for k, (segment, op) in enumerate(segments):
        position += len(op)
        here, position = position, position + len(segment)
        fed = previous if op in ("|", "|&") else None  # the segment piped into this one
        # The `{ …; }` or `( … )` piped into it whole (`fed` is only its last segment): _sender_stdin_read's.
        _STATE["fed_group"] = _group_before(command[: here - len(op)]) if fed is not None else None
        if op in ("|", "|&"):
            piped_at = (paren_depth, brace_depth)  # in a later member of a pipeline, whose commands run at once
        elif op in (";", "\n", "&&", "||") and piped_at is not None:
            if paren_depth <= piped_at[0] and brace_depth <= piped_at[1]:
                piped_at = None  # the pipeline ended: what follows runs after it
        next_op = segments[k + 1][1] if k + 1 < len(segments) else ""
        inside = next((span for span in function_bodies if here < span[1] and position > span[0]), None)
        if inside != in_body:
            if saved_words is not None:
                _leave_body(saved_words, None)
            saved_words = _enter_body(depth) if inside is not None and inside[2] else None
            in_body = inside
        _STATE["defining"] = outer_defining or (inside[2] if inside is not None else False)
        judge_bodies(position)
        _STATE["seq"] += 1  # the order segments run in, for the scripts they write and run (_script_escape)
        # The here-documents this command takes run their substitutions now, with the variables set so far.
        results += [(here, found) for found in _expanding_bodies(segment, depth)]
        unparsed, _STATE["unparsed"], _STATE["parsing"] = _STATE["unparsed"], False, True
        clean, targets, reads, strings = _redirects(segment)
        words = _tokens(clean)
        _STATE["parsing"] = False
        # A segment that doesn't parse is the gate's misreading (a real unclosed quote is a syntax error, and nothing
        # runs): it fails closed only where it may hide a read (a reading command or an input redirect).
        _STATE["unparsed"] = unparsed or (_STATE["unparsed"] and _reads_something(words, reads))
        _record_vars(words)
        # The same words, with what their quotes keep literal marked so (see _SHIELD): a quoted regex
        # (`grep -o "a/(b|c)[^/]*/…"`) is no glob for the read checks, and a quoted `rea?` no glob as a program.
        literal_words, literal_reads = words, reads
        shielded = _shield_quoted(segment)
        if shielded != segment:
            kb_clean, _writes, literal_reads, _strings = _redirects(shielded)
            literal_words = _tokens(kb_clean)
        escaped = _shield_escaped(shielded)
        word_literals = literal_words if escaped == shielded else _tokens(_redirects(escaped)[0])
        words, literal_words, word_literals = map(_perl_timeout, (words, literal_words, word_literals))
        # Where a word is no program: a `case` pattern list (`*.md|*.txt)`), arithmetic (`(( ($n + 1) * 2 ))`,
        # `$(( $n + 1 ))`), a `[[ … ]]` test's operands (split at its `||`), and an array's words (`arr=("$@")`).
        # `case` and `[[` count only as the keyword itself, bare in the text (`"case"` is a program's name), and a
        # pattern list or a test ends with its simple command.
        head = _raw_head(segment)
        if op in (";", "\n", "&"):
            in_test = False  # a test ends with its simple command
        if head == "case":
            in_case, patterns = in_case + 1, True
        elif in_case and op == ";" and k > 0 and segments[k - 1] == ("", ";"):
            patterns = True  # after `;;`
        pattern = patterns and head != "case"
        # A pattern may start a line of its own: after `case … in⏎`, after `;;⏎`, or after a blank line, and `(*)`
        # opens with `(` (review of #840, round 3: a script's multi-line `case` read `*)` as a glob program).
        keep = not segment.strip() or (head == "case" and segment.split()[-1:] == ["in"])
        if next_op not in ("|", "(") and not keep:
            patterns = False  # the list ends at its `)`, and with its simple command (`(` may open a pattern)
        if head == "esac" and in_case:
            in_case, patterns = in_case - 1, False
        if arith_depth:
            arith_depth += (op == "(") - (op == ")")
        elif op == "(" and k > 0 and segments[k - 1] == ("", "("):
            arith_depth = 2
        test = in_test
        if head == "[[":
            in_test = "]]" not in words  # the words without their redirects: `]]>/dev/null` ends it too
        elif in_test and "]]" in words:
            in_test = False
        items = op == "(" and k > 0 and segments[k - 1][0].rstrip().endswith("=")
        if items and next_op == ")":
            _record_array(segments[k - 1][0], words)  # `cmd=(git status)`: "${cmd[@]}" is those words
        skip = pattern or arith or arith_depth > 0 or test or items or _STATE["literals"] > 0
        _STATE["no_scripts"] = skip  # a case pattern, arithmetic, a test's operands, an array's words: no program
        # The substitutions the walk took out of this segment (by now each is SUBST in its text), for the one
        # computed command word a run-written script may have: where a program is, `"$(command -v NAME)"`, or a
        # variable only ever set to that (review of #840, round 10).
        in_segment = [body for at_, body in taken if here <= at_ < position]
        cmdv_body = len(in_segment) == 1 and bool(_COMMAND_V_BODY.fullmatch(in_segment[0]))
        for word in words:
            set_here = _ASSIGN.match(word)
            if set_here is None:
                break
            name = set_here[1]
            _STATE["cmdv"][name] = (
                cmdv_body and word[set_here.end() :].strip('"') == SUBST and _STATE["cmdv"].get(name, True)
            )
        cmdv_ok = _cmdv_word(words)
        _STATE["cmdv_ok"] = cmdv_ok
        variants = [(words, word_literals)] if skip else _command_word_variants(words, word_literals)
        named_here = {name for a, name in located_at if here <= a < position}
        if named_here and words and all(_ASSIGN.match(w) for w in words):
            for word in words:  # `c=$(command -v cat)`: c names a program the command found with `command -v`
                (
                    _STATE["cmdv_vars"].add
                    if word.split("=", 1)[1].strip('"') in named_here
                    else _STATE["cmdv_vars"].discard
                )(word.split("=", 1)[0])
        elif words and all(_ASSIGN.match(w) for w in words):
            _STATE["cmdv_vars"].difference_update(w.split("=", 1)[0] for w in words)
        if not skip and SUBST in segment and not isinstance(variants, str):
            # A `command -v` program with an operand the gate can't know (`"$(command -v cat)" "$(printf …)"`): the
            # computed command word main denies, as before (review of #840, round 3); with known operands it is
            # judged as the program it names.
            head_at = next(iter(_command_word_indexes(words)), None)
            head_word = words[head_at] if head_at is not None else ""
            ref = _VAR_WORD.fullmatch(head_word.strip('"'))
            if head_word.strip('"') in named_here:
                variants = denied_word("substitution")
            elif ref is not None and ref[1] in _STATE["cmdv_vars"]:
                variants = denied_word("computed")
        if not isinstance(variants, str):  # the read checks keep the words as before where none was filled in
            variants = [(w, literal_words if lit is word_literals else lit) for w, lit in variants]
        array = bool(words) and next_op == "(" and words[-1].endswith("=")  # `c=(read HOME)`
        paren_depth += (op == "(") - (op == ")")
        leading = list(itertools.takewhile(lambda w: w in _COMPOUND_WORDS, segment.split()))
        compound = max(0, compound + sum(w in _OPENERS for w in leading) - sum(w in _CLOSERS for w in leading))
        brace_depth = max(0, brace_depth + leading.count("{") - leading.count("}"))
        if op in (";", "\n", "||", "&"):
            here_depth = (paren_depth, compound, brace_depth)
            maybe = [
                (c, o, None if w is not None and all(a <= b for a, b in zip(here_depth, w, strict=True)) else w)
                for c, o, w in maybe
            ]
        certain = (
            op in ("", ";", "\n", ")")
            and next_op not in ("|", "|&")
            and paren_depth <= 0
            and compound == 0
            and bool(_STATE["body_depths"])
            and _STATE["body_depths"][-1] == depth
        )
        _record_command_words(words, array, certain)
        found = variants if isinstance(variants, str) else None
        top = _top()
        if found is not None and top is not None and top[2] == RUN_WRITTEN and found.startswith(COMMAND_WORD_FORM):
            # A run-written script's command word the gate can't work out (a substitution, a glob), where the top
            # level denies it: the tooling runs write does this (`exec "$(command -v scoutctl)" kb …`: the replay
            # of #840), so it is guessed at as a computed word is (_segment_escape) and recorded, unless it is the
            # program of an eval or `sh -c` (review of #840, round 9).
            # Only that shape: any other substitution, and a glob, may name a script file (`"$(printf tmp/x.sh)"`,
            # `tmp/x*.sh`) whose text the gate can't read, so it stands (review of #840, round 10).
            word_at = next(
                (i for i in _command_word_indexes(words) if _dynamic(words[i]) or _GLOB_CHARS.search(words[i])), None
            )
            located = word_at is not None and words[word_at] == SUBST and cmdv_body
            if word_at is not None and located and not _STATE.get("handed") and not skip:
                _STATE["cmdv_ok"] = True
                guess = [*words[:word_at], _UNKNOWN_READER, *words[word_at + 1 :]]
                found = _segment_escape(
                    guess, guess, segment, targets, literal_reads, strings, fed, cwd, oldpwd, depth, next_op
                )
        resolved = words
        for words_, literal_ in [] if isinstance(variants, str) else variants:
            if _KB_READ is not None:
                _record_listed_reads(words_, fed)
            _STATE["cmdv_ok"] = cmdv_ok  # a nested walk (a function's body) may have set it for its own words
            found = _segment_escape(
                words_, literal_, segment, targets, literal_reads, strings, fed, cwd, oldpwd, depth, next_op
            )
            if found is None and not skip and _KB_READ is not None:
                found = _path_word_form(words_)
            if resolved is words and words_ is not words:
                resolved = words_
            if found is not None:
                break
        # zsh's `{ a } always { b }` and `for i (1 2) cmd` hold a second command in the same words: each is judged.
        for j in [] if found is not None or skip else _inner_starts(words, clean):
            inner = _command_word_variants(words[j:], word_literals[j:])
            if isinstance(inner, str):
                found = inner
                break
            for words_, literal_ in inner:
                literal_ = literal_words[j:] if literal_ == word_literals[j:] else literal_
                found = _segment_escape(
                    words_, literal_, segment, targets, literal_reads, strings, fed, cwd, oldpwd, depth, next_op
                )
                if found is None and _KB_READ is not None:
                    found = _path_word_form(words_)
                if found is not None:
                    break
            if found is not None:
                break
        # The same segment from each other folder the shell may be in (a `cd` before it may have been refused).
        others = [(c, o) for c, o, w in maybe if w is None and c != cwd]
        if found is None and not isinstance(variants, str):
            for other_cwd, other_old in others:
                for words_, literal_ in variants:
                    found = _segment_escape(
                        words_, literal_, segment, targets, literal_reads, strings, fed, other_cwd, other_old, depth,
                        next_op,
                    )  # fmt: skip
                    if found is not None:
                        break
                if found is not None:
                    break
        if _SCRIPT is not None and not skip:
            _record_script_writes(resolved, literal_words, segment, strings, cwd, fed)
        _after_segment(words)
        if _KB_READ is not None:
            _planted_done(depth)
        grown = len(_STATE["made_links"]) + len(_STATE["opaque_trees"])
        _record_made_links(resolved, cwd, word_literals if resolved is words else None)
        if piped_at is not None and len(_STATE["made_links"]) + len(_STATE["opaque_trees"]) > grown:
            # A link or extract in a later member of a pipeline may run before a write in an earlier one; one in
            # its first member, or a pipeline after it (`tar -C q 2>&1 | tail`), runs in the text's order.
            _STATE["reorders"] = True
        if found == "env":
            return "env"
        found = _segment_found(found, words)
        results.append((here, found))
        if _KB_READ is not None:
            _STATE["links"].extend(_link_targets(words, cwd))
            change = _changes_folders(words)
            if change and _STATE["fs_changed"] != "vault-copy":
                _STATE["fs_changed"] = change
        previous = segment if resolved is words else _resolved_text(segment, words, resolved)
        located_here = any(here <= a < position for a, _name in located_at)
        if resolved is not words or located_here:  # for the gate's text check too (raw_read), in its folder
            # With the substitutions the walk couldn't know put back as written: `"$(command -v cat)"
            # "$(printf knowledge-base/x)"` is checked as `cat "$(printf knowledge-base/x)"` is (review of #840,
            # round 3).
            spans_here = [text for a, text in unknown_at if here <= a < position]
            checked = previous
            if spans_here and checked.count(SUBST) == len(spans_here):
                for text in spans_here:
                    checked = checked.replace(SUBST, text, 1)
            RESOLVED.append(f"cd {shlex.quote(cwd)} && {checked}" if cwd else checked)
            top_ = _top()
            if top_ is not None:  # a line of a script's text: judged as the script's mode has it
                RESOLVED_WHY[len(RESOLVED) - 1] = (top_[1], FULL if _handed_kb() else top_[2], top_[0])
        assigned = [w.split("=", 1)[0] for w in words if re.fullmatch(r"[A-Za-z_]\w*=.*", w)]
        lead = [w for w in words if not re.fullmatch(r"[A-Za-z_]\w*=.*", w)][:1]
        sets_code = any(_LOADS_CODE.fullmatch(n) for n in assigned)  # `PYTHONPATH=x`: the environment Python reads
        name = (
            TRUSTED_SCRIPT if _STATE.get("trusted_now")
            else VAULT_SCRIPT_RUN if _STATE.get("vault_now")
            else (lead[0] if lead else "=")
        )  # fmt: skip
        _STATE["trusted_now"] = _STATE["vault_now"] = False
        _STATE["prior"].append((name, [_into(cwd, t) for t in targets], sets_code))  # for _bare_run
        if _KB_READ is not None:  # for the gate's text check, from each other folder the shell may be in
            RESOLVED.extend(f"cd {shlex.quote(c)} && {previous}" if c else previous for c, _o in others)
        if _FOLDER is not None:
            for where_ in dict.fromkeys([cwd, *(c for c, _o in others)]):
                _record_removed(words, where_)  # wherever it may run: what it may remove may be gone
            # A folder counts as made only where the segment surely runs, and before what follows: not in a
            # substitution, a subshell, a branch or loop, a function body, a pipeline, nor after `&&`/`||`.
            if (
                depth == 0
                and op not in ("&&", "||", "|", "|&")
                and next_op not in ("|", "|&")
                and piped_at is None
                and paren_depth <= 0
                and compound == 0
                and inside is None
            ):
                _record_made(_made_folders(words, cwd))
            if words[:1] == ["dirs"] and len(words) > 1:
                stack = []  # `dirs -c`, zsh's `dirs a b`: the stack is the shell's now
            if _OLDPWD_SET.search(segment):
                oldpwd = _assigned_oldpwd(words, cwd)
                if oldpwd is not None and oldpwd.startswith(UNPLACED_CWD):
                    oldpwd = _UNKNOWN_CWD  # where `cd -` goes is one the gate can't tell: it may be the KB (#840)
                maybe = [(c, oldpwd, w) for c, _o, w in maybe]
        sourced = _STATE.get("sourced_cwd")
        if sourced is not None and sourced[0] == depth:  # a sourced script's `cd` moved this shell (review of #840)
            cwd, oldpwd, _STATE["sourced_cwd"] = sourced[1], (_UNKNOWN_CWD if sourced[2] else cwd), None
            maybe = []
        # A non-empty CDPATH set, prefix or not (`CDPATH=knowledge-base; cd people`), sends a relative `cd` to a
        # folder the gate doesn't follow (review of #840, round 2); an empty one changes nothing.
        if any(
            m[1] in ("CDPATH", "cdpath") and w[m.end() :].strip("\"'()") for w in words if (m := _ASSIGN_ANY.match(w))
        ):
            _STATE["cdpath"] = True
        bare = words
        while bare and _ASSIGN.match(bare[0]):
            bare = bare[1:]
        if bare[:1] in (["cd"], ["pushd"], ["chdir"], ["popd"]):
            wait = (paren_depth, compound, brace_depth) if next_op == "&&" else None
            landed, stays = _cd_folders(bare, cwd, oldpwd, seen, stack)
            # `CDPATH=.. cd .` looks for `.` in `..` first: where it lands is unknown (review of #855, round 4).
            if any(w.startswith("CDPATH=") for w in words[: len(words) - len(bare)]):
                landed, stays = UNPLACED_CWD, [landed, *stays]
            dests = [w for w in bare[1:] if w not in ("-L", "-P", "-e", "-@", "-q", "-s", "--")]
            dest = _substitute(dests[0])[0] if dests else "~"
            relative = bool(dests) and not dest.startswith(("/", "~", "./", "../", "-")) and dest != "."
            if (
                (_STATE["cdpath"] and bare[0] != "popd" and relative)
                or (
                    _STATE.get("dirs_unknown")
                    and (_DIR_STACK.match(dest) or (bare[0] in ("pushd", "popd") and not dests))
                )
                or dest.startswith(_UNKNOWN_CWD)
                or (dest == "-" and oldpwd == _UNKNOWN_CWD)
                or _put_pwd(_tilde_dirs(dest), cwd, oldpwd).startswith(_UNKNOWN_CWD.rstrip("/"))  # `cd $OLDPWD`
            ):
                # A folder the gate can't tell (a sourced script's `cd` or `pushd`, a CDPATH set): relative reads
                # after it may be of the KB (review of #840)
                landed, stays = _UNKNOWN_CWD, [landed, *stays]
            moved: list[tuple[str, str | None, tuple[int, int, int] | None]] = []
            for c, o, w in maybe:
                if w is not None:
                    moved.append((c, o, w))  # after a refused `cd x &&`: this one didn't run either
                    continue
                there, more = _cd_folders(bare, c, o, seen, [])
                moved += [(there, c, None), *((m, o, None) for m in more)]
            moved += [(s, oldpwd, wait) for s in stays]
            if cwd not in seen:
                seen.append(cwd)
            if bare[0] == "pushd" and bare[1:2] == ["-n"]:
                # bash's: the folder goes on the stack for a later `popd`, whose order the gate stops following
                seen += [f for f in (_into(cwd, d) for w in bare[2:3] for d in _substitute(w)) if f not in seen]
                stack = []
            elif bare[0] == "pushd" and any(_STACK_ENTRY.fullmatch(w) for w in bare[1:]):
                stack = []  # a rotation: the stack's order is the shell's
            elif bare[0] == "pushd":
                stack.append(cwd)
            elif bare[0] == "popd" and len(bare) > 1:
                stack = []  # `-n`, `+N`: which entry goes is the shell's
            elif bare[0] == "popd" and stack:
                stack.pop()
            cwd, oldpwd = landed, cwd
            maybe = []
            for c, o, w in sorted(moved, key=lambda m: m[2] is not None):  # one that counts now, first
                if c != cwd and c not in [m[0] for m in maybe]:
                    maybe.append((c, o, w))
            if len(maybe) > MAX_FOLDERS:
                maybe, _STATE["capped"] = maybe[:MAX_FOLDERS], True
    if saved_words is not None:
        _leave_body(saved_words, None)
    _STATE["defining"] = outer_defining
    judge_bodies(len(command) + 1)
    for number in own:  # a body no segment named (the walk misread its command): judged as before, at the end
        results += [(len(command), found) for found in _expanding_bodies(f"__scout_hd_{number}__", depth)]
    _STATE["end_cwd"] = cwd  # where the walk left the shell: a sourced script's `cd` moves its caller
    return _merge([found for _, found in sorted(results, key=lambda r: r[0])], detach)


# A name a program sets, spelled whole: a protected name, alone or before `=`.
_PROTECTED_WHOLE = re.compile(rf"(?:{_PROTECTED_NAMES})")
# What an expansion leaves of a word built at run time: a name (no `/`, `.`, space), so it may name a variable.
_NAME_LEFT = re.compile(r"[A-Za-z0-9_]*")
# The programs an unknown one may be, judged as each: git (its hooks, its config), and the ones that write files.
_GUARDED = ("git", "cp", "mv", "ln", "rm", "tee", "install", "rsync", "chmod", "sed")


# The names that matter, for a pattern an unknown program is given (`unset -m 'G*'`, `typeset -m 'H?ME'`).
_PROTECTED_LIST = (
    "HOME", "XDG_CONFIG_HOME", "SCOUT_MODE", "SCOUT_READER", "GIT_CONFIG", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_PARAMETERS",
)  # fmt: skip


_POSIX_CLASSES = {
    "upper": "A-Z", "lower": "a-z", "alpha": "A-Za-z", "digit": "0-9", "alnum": "A-Za-z0-9", "word": "A-Za-z0-9_",
    "xdigit": "0-9A-Fa-f",
}  # fmt: skip
# What a pattern of names may be made of: name characters and zsh's pattern syntax (no `.`, `/` or space).
_NAME_PATTERN = re.compile(r"[A-Za-z0-9_*?\[\]()|^!:#~<>\\-]+")
_PATTERN_SYNTAX = re.compile(r"[*?\[(|^#~<]")


def _zsh_pattern(pattern: str) -> re.Pattern[str] | None:
    """A zsh pattern of names as a regular expression: `*`, `?`, brackets (`^`/`!`, POSIX classes), `(a|b)`; None
    for syntax the gate doesn't model (extendedglob's `^`, `~`, `#`, `<1-5>`)."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if c == "*":
            out.append(".*")
        elif c == "?":
            out.append(".")
        elif c == "[":
            j, chars = i + 1, []
            negate = j < len(pattern) and pattern[j] in "^!"
            j += negate
            if j < len(pattern) and pattern[j] == "]":
                chars.append("\\]")
                j += 1
            while j < len(pattern) and pattern[j] != "]":
                if pattern.startswith("[:", j):
                    k = pattern.find(":]", j + 2)
                    if k < 0 or pattern[j + 2 : k] not in _POSIX_CLASSES:
                        return None
                    chars.append(_POSIX_CLASSES[pattern[j + 2 : k]])
                    j = k + 2
                    continue
                chars.append("-" if pattern[j] == "-" else re.escape(pattern[j]))
                j += 1
            if j >= len(pattern):
                return None
            out.append("[" + ("^" if negate else "") + "".join(chars) + "]")
            i = j
        elif c == "(":
            out.append("(?:")
        elif c in ")|":
            out.append(c)
        elif c in "^~#<>":
            return None
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return re.compile("".join(out))
    except re.error:
        return None


def _named_pattern(literal_operands: list[str]) -> str | None:
    """The form of a pattern of names an unknown program is given (`unset -m 'H?ME'`, `typeset -m 'H(O)ME=/x'`)
    that matches one that matters, or that the gate can't read (a name built at run time, extendedglob)."""
    for word in literal_operands:
        part = _unshield(word).split("=", 1)[0]
        if not _PATTERN_SYNTAX.search(part) or not _NAME_PATTERN.fullmatch(part):
            continue
        rx = _zsh_pattern(part)
        if rx is None:
            return HOME_FORM
        for name in _PROTECTED_LIST:
            if rx.fullmatch(name):
                return _name_form(name) or HOME_FORM
    return None


def _named_setting(operands: list[str]) -> str | None:
    """The form of an operand that names a variable an unknown program may set (``read HOME``, ``export HOME=x``,
    ``printf -v HOME``): a protected name spelled whole, or a name built at run time (``${:-HO}ME``, ``$n``) that
    may be one. A path (``$HOME/x``) or text with a space (``'fix HOME path'``) names none."""
    for word in operands:
        name = word[2:] if word.startswith("-v") and len(word) > 2 else word.split("=", 1)[0]
        name = re.split(r"[\[?]", name, maxsplit=1)[0]  # `HOME[1,-1]`, zsh's `read 'HOME?prompt'`
        if _PROTECTED_WHOLE.fullmatch(name):
            return _name_form(name) or HOME_FORM
        if _STATE["defining"]:
            continue  # `"$@"` in a definition: each call is judged with the words it is given
        if ("$" in name or "`" in name) and _NAME_LEFT.fullmatch(_WORD_REF.sub("", _BRACED.sub("", name))):
            values = _substitute(name)
            if any("$" in v or "`" in v for v in values):
                return HOME_FORM  # a name the gate can't read: it may be HOME
            for value in values:
                if _PROTECTED_WHOLE.fullmatch(value.split("=", 1)[0]):
                    return _name_form(value.split("=", 1)[0]) or HOME_FORM
    return None


def _unknown_reader_escape(
    words: list[str],
    literal_words: list[str],
    reads: list[str],
    targets: list[str],
    cwd: str,
    oldpwd: str | None,
    *,
    removes: bool = True,
) -> str | None:
    """A program the gate can't name (_UNKNOWN_READER). It may set a variable it is given (`read HOME`), so an
    operand that names a setting is denied as changing it (_named_setting). It may be git or a program that writes
    files, so it is judged as each (_GUARDED), with every operand a path it may write or remove. And it may read
    every operand, a folder's files too: each is judged as a recursive read (KB_READ_HOW "covers"), and as a read
    of Scout's secrets."""
    at = words.index(_UNKNOWN_READER)
    operands = [w for w in words[at + 1 :] if w != "--"]
    found = _named_setting(operands)
    if found is None and _UNKNOWN_READER in literal_words:
        found = _named_pattern(literal_words[literal_words.index(_UNKNOWN_READER) + 1 :])
    if found is not None:
        return found
    for program in _GUARDED:
        if not removes and program in ("rm", "mv"):
            # In the vault's own script, not as a program that removes its operands: `"$tool" . notes/*.json` is
            # no `rm .` (the replay of #840); what it may write still counts.
            continue
        guessed = [*words[:at], program, *words[at + 1 :]]
        found = _words_escape(guessed, 0) or _hook_write_form(guessed, targets, cwd, guess=True)
        # A guess's subcommand being a variable (`$p "$@"` as `git "$@"`) says nothing: only what it spells counts.
        if found is not None and found not in ("detach", "git <unknown>"):
            return found
    if _PROTECT is not None:
        for word in operands:
            for value in _substitute(word):
                if value and not value.startswith("-") and "$" not in value and "`" not in value:
                    found = _check(value, removes, cwd)
                    if found is not None:
                        return found
    literal = (
        literal_words[literal_words.index(_UNKNOWN_READER) + 1 :] if _UNKNOWN_READER in literal_words else operands
    )
    if _SECRET is not None or _KB_READ is not None:
        found = _secret_read(["cat", *literal], reads, cwd)
        if found is not None:
            return found
    if _KB_READ is not None:
        for word in [*literal, *reads]:
            for part in (word, word.split("=", 1)[1] if word.startswith("-") and "=" in word else None):
                if part and not part.startswith("-"):
                    found = _judge_read(part, cwd, "covers", oldpwd)
                    if found is not None:
                        return found
    return None


# --- script files -------------------------------------------------------------------------------------------------
# A file a run's command runs (`sh x.sh`, `bash x.sh`, `./x.sh`, `exec x.sh`, `env x.sh`, `xargs sh`, `find -exec sh
# {} \;`) or sources (`source x.sh`, `. ./x.sh`) holds commands its text doesn't show (review of #817, round 8): the
# gate reads it (_SCRIPT: scout.kb.script_files) and judges its text as part of the command, with the same rules and
# its arguments put in for `$1`… as a function call's are, nested no deeper than MAX_DEPTH. Scout's own scripts are
# trusted as scoutctl is. A FIFO, a device, a file too big, or a path the gate can't work out is refused
# (SCRIPT_FORM), as is a file the command itself writes before it runs it, unless what it writes is a literal
# (`printf '…' > x.sh`, `echo … >> x.sh`, `cat > x.sh <<'EOF'`), which is judged as the file's text. So is one it
# writes after (a loop runs it again), and any script run in a command with a writer the gate can't follow (an
# interpreter, an archive, a git checkout, a path it can't work out): what that writes may be the script. A script
# that isn't there (and isn't written) only fails.

# What xargs or find hands a script it runs as arguments: unknown to the gate.
_FED = "$__scout_fed__"
_COPIERS = {"cp", "mv", "ln", "install", "gcp", "gmv", "gln", "ginstall"}
# Programs that write files the gate can't name: a script run in the same command may be one of them.
_BLIND_WRITERS = {
    "tar", "gtar", "bsdtar", "unzip", "funzip", "7z", "7za", "7zz", "7zr", "cpio", "bsdcpio", "pax", "ditto", "patch",
    "rsync", "curl", "wget", "make", "gmake", "split", "csplit", "uudecode", "base64", "openssl", "xxd", "rename",
}  # fmt: skip
_GIT_WRITERS = {
    "checkout", "restore", "switch", "reset", "stash", "apply", "am", "merge", "pull", "cherry-pick", "revert",
    "rebase", "clone", "worktree", "read-tree", "checkout-index", "mv", "archive", "format-patch", "bisect",
    "sparse-checkout", "submodule",
}  # fmt: skip
# Options that make a printing git command run a program of its own (a textconv or diff driver, a filter), which may
# write anything: `git show` and `git cat-file` write only with these (or `--output`).
_GIT_PROGRAM_OPTIONS = ("--textconv", "--ext-diff", "--filters")
_AWKS = {"awk", "gawk", "mawk", "nawk"}
# A sed program's `w FILE` (or `s/a/b/w FILE`): it writes that file.
_SED_WRITE = re.compile(r"(?:^|[;}\s/])[wW]\s")


@dataclass(frozen=True)
class _Write:
    seq: int  # the segment it happens in (_STATE["seq"])
    path: str  # absolute, as the gate resolved it
    append: bool  # `>>`: added to what is there
    content: list[str] | None  # what it writes (each way the shell may print it), None when the gate can't know
    tree: bool = False  # a copy's target: everything below it may be written
    key: str = ""  # its path as the disk may take it: links resolved, case and Unicode form folded (_path_key)
    inode: tuple[int, int] | None = None  # the file it writes, where one is there: another name for it is it too


def _path_key(path: str) -> str:
    """``path`` as the disk may take it: its links resolved (a symlink, a symlinked folder) and folded (NFC and
    case: macOS's disk takes `NEW.sh` and `new.sh` as one file; review of #840, round 10)."""
    from scout.kb.raw_read import fold

    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        real = path
    return fold(real)


def _inode(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino)


@dataclass
class _Run:
    seq: int  # the segment that runs it
    path: str
    tracked: bool  # the vault's own (git, unchanged): writers inside other tracked scripts don't count against it
    end: int = 0  # the last segment of its own text's walk: what it does itself never counts against it
    vault: bool = False  # git has it unchanged (the vault's own or run-written): a writer not handed it is recorded


@dataclass(frozen=True)
class _Blind:
    seq: int
    in_tracked: bool  # inside the text of a script the vault tracks
    targets: tuple[str, ...] = ()  # the paths it was handed (and the folder it writes into, for some): absolute
    shallow: bool = False  # a fetch: it writes a file of its own in a folder it is handed, never below it
    exact: bool = False  # a fetch whose output paths are all literal: it writes those and nothing else
    unplaced: bool = False  # a write to a path the gate can't place (`> "$x"`): it may be any file


def _reset_script_writes() -> None:
    _STATE.update(
        seq=0,
        writes=[],
        blind=[],
        script_runs=[],
        recording=[],
        handed_kb=[],
        cmdv={},
        cmdv_ok=False,
        repeats=False,
        cmdv_vars=set(),
        cache_hits=[],
    )


# What may run a segment again, beside the ones after it, or after them: a loop, a pipe, a background job, a trap or
# zsh's TRAP* function, eval, xargs, find -exec, zsh's foreach and repeat, a coprocess. A writer the gate can't follow
# that comes after a script counts then, since the script may run after it (review of #840, round 3).
_SCRIPT_REPEATS = re.compile(
    r"(?<![\w.-])(?:for|while|until|select|repeat|foreach|trap|eval|xargs|parallel|coproc|TRAP[A-Z]+)(?![\w.-])"
    r"|-exec(?:dir)?\b|(?<!\|)\|(?!\|)|(?<![&>])&(?![&>])"
)


def _script_lookup(raw: str, how: str) -> list[Script] | None:
    cache: dict[tuple[str, str], list[Script] | None] = _STATE["script_cache"]
    if (raw, how) not in cache:
        assert _SCRIPT is not None
        cache[(raw, how)] = _SCRIPT(raw, how)
    return cache[(raw, how)]


def _in_folder(path: str, cwd: str) -> str:
    """``path`` as the shell hands it over, from the folder ``cwd`` (run_escape's) it runs in."""
    return path if path.startswith(("/", "~", "$")) else cwd + path


# Marks a verdict an untracked script's text reached inside a tracked one's: the tracked script's records don't take
# it (_record). Taken off before run_escape returns.
_KEEP = "\ue020"  # a private-use character no command spells


# How a script's text is judged (the recording stack's modes): the vault's own (git tracks it unchanged and no run's
# commit made it so) records its KB reads and what the gate can't follow; one a Scout run last committed records only
# what the gate can't follow (its reads, settings and writes stand: the coordinator's middle ground for the tooling
# dreaming writes); any other is judged in full.
OWN, RUN_WRITTEN, FULL = "own", "run", "full"
# The one computed command word a run-written script may have guessed at: where a program is, `"$(command -v x)"`.
_COMMAND_V_BODY = re.compile(r"\s*command\s+-v\s+[A-Za-z0-9_.+-]+\s*")
_VAR_WORD = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")


def _command_v_output(body: str) -> str | None:
    """What `$(command -v NAME)` prints, as the program it names: NAME, where it is a function the command defines,
    a builtin or a program on the run's PATH, so `c=$(command -v sh); $c x.sh` is `sh x.sh` and judged so (review
    of #840, round 2). A NAME it can't find prints nothing, which is no program: unknown (None), as before."""
    if not _COMMAND_V_BODY.fullmatch(body):
        return None
    name = body.split()[-1]
    return name if name in _STATE["functions"] or _launches(name) else None


def _cmdv_word(words: list[str]) -> bool:
    """Whether the segment's command word is a variable only ever set to `"$(command -v NAME)"` (_run_escape)."""
    if not any("$" in w for w in words):
        return False
    at = next((i for i in _command_word_indexes(words) if _dynamic(words[i])), None)
    ref = _VAR_WORD.fullmatch(words[at].strip('"')) if at is not None else None
    return ref is not None and bool(_STATE["cmdv"].get(ref[1]))


def _top() -> tuple[str, str, str, bool] | None:
    """The script whose text the walk is in (the innermost): its path, what it is, its mode, and whether its text
    names the KB anywhere."""
    stack: list[tuple[str, str, str, bool]] = _STATE["recording"]
    return stack[-1] if stack else None


def _recording() -> str | None:
    """The script whose text the walk is in (the innermost), when it records anything (OWN or RUN_WRITTEN)."""
    top = _top()
    return top[0] if top is not None and top[2] != FULL else None


# What the command handed the script whose text the walk is in (the innermost), when it handed the KB: the folded
# values that name it, "$NAME" for each variable that carries one, or HANDED_ALL when every read of the script may be
# the command's (it runs in a KB folder, is handed a list of KB paths, or its arguments read the KB as a command).
HANDED_ALL = "*"
# Not the KB: the command sets the script's environment (`X=1 sh s.sh`, an export), which its text may read.
ENV_HANDED = "\0env"


def _handed() -> tuple[str, ...]:
    stack: list[tuple[str, ...]] = _STATE["handed_kb"]
    return stack[-1] if stack else ()


def _handed_kb() -> bool:
    """Whether every read of the script whose text the walk is in may be the KB the command handed it."""
    return HANDED_ALL in _handed()


def _handed_read(raw: str | None) -> bool:
    """Whether the read of ``raw`` in the script whose text the walk is in is of what the command handed it: a KB
    path it was handed (filled into its text, in any letter case), a variable that carries one, or anything when it
    was handed the KB as a whole (review of #840, round 2; round 3: the script's own committed reads stay its own,
    recorded, as kb-move.sh's are)."""
    handed = _handed()
    if not handed:
        return False
    if HANDED_ALL in handed:
        return True
    if raw is None:
        return False
    from scout.kb.raw_read import fold

    folded = fold(_unshield(raw))
    for one in handed:
        if one.startswith("$"):
            if re.search(r"\$\{?" + re.escape(one[1:]) + r"(?![A-Za-z0-9_])", raw):
                return True
        elif one and one in folded:
            return True
    return False


def in_script_handed_kb(raw: str | None = None) -> bool:
    """Whether the walk is in the text of the vault's own (or a run-written) script the command handed the KB, and
    ``raw`` is what it handed: a read there that the gate can't place counts as a KB read (_record)."""
    top = _top()
    return top is not None and top[2] != FULL and _handed_read(raw)


def _judged_why() -> str:
    """What the script whose text the walk is in (the innermost) is, for a deny's first line, or "" (none)."""
    top = _top()
    return top[1] if top is not None else ""


# Names a run may not set (HOME, PATH, the run's own, git's config): a literal one in a segment of the vault's own
# script, or a variable's value so far, is a change it makes, not a name it builds (_segment_found).
_SET_NAMES = re.compile(
    r"(?<![A-Za-z0-9_])(?:HOME|PATH|XDG_CONFIG_HOME|SCOUT_MODE|SCOUT_READER|GIT_[A-Z0-9_]+)(?![A-Za-z0-9_])"
)


def _segment_found(found: str | None, words: list[str]) -> str | None:
    """A segment's verdict inside a script's text: recorded as the script's mode has it (_record), a setting of a
    name the vault's own script builds at run time (`read "$v"`, `export "$k=1"`) too, when no name a run may not set
    is spelled there or set before. The first deny that stands notes what the script is (DENIED_IN)."""
    top = _top()
    if top is None or found is None:
        return found
    if found == HOME_FORM and top[2] == OWN:
        # Spelled in the segment, or a value a variable holds so far (`n=HOME` a line before `read -r "$n"`).
        held = any(_SET_NAMES.fullmatch(v.strip("'\"")) for values in _STATE["vars"].values() for v in values)
        literal = _SET_NAMES.search(" ".join(words)) or _STATE["vars"].get("HOME") is not None or held
        if not literal:
            return _record(denied_word("computed"))
    found = _record(found)
    if found is not None and not found.startswith(_KEEP) and not DENIED_IN:
        DENIED_IN.append(top[1])
    return found


def _blind(
    args: list[str] | None = None,
    cwd: str = "",
    *,
    here: bool = False,
    shallow: bool = False,
    exact: bool = False,
    unplaced: bool = False,
) -> None:
    """A writer the gate can't follow, with the paths it is handed (``args``) and, ``here``, the folder it runs in
    (an archive, a git checkout or a fetch writes there without being told)."""
    top = _top()
    targets = list(_operand_paths(args or [], cwd))
    if here:
        found = _script_lookup(_in_folder(".", cwd), "locate")
        targets += [s.path for s in found or []]
    in_tracked = top is not None and top[2] == OWN
    _STATE["blind"].append(_Blind(_STATE["seq"], in_tracked, tuple(targets), shallow, exact, unplaced))


def _operand_paths(args: list[str], cwd: str) -> list[str]:
    """The paths ``args`` name that the gate can place (`--out=x`'s x too); a word it can't is no path of the
    script's it can see, and is left out."""
    out: list[str] = []
    for arg in args:
        if arg.startswith("-"):
            if "=" not in arg:
                continue
            arg = arg.split("=", 1)[1]
        for value in _substitute(_tilde_dirs(arg)):
            if not value or _dynamic(value) or value.startswith("/dev/"):
                continue
            out += [s.path for s in _script_lookup(_in_folder(value, cwd), "locate") or []]
    return out


def _record(found: str | None) -> str | None:
    """A verdict in the text of a script that records (_recording): what its mode records is recorded against the
    script, not denied (:func:`_recordable`). Everything else stands: a changed HOME, PATH or GIT_*, a hook skip, a
    protected write, a detach, git's own forms, and in a run-written script its KB reads and unjudged writes."""
    top = _top()
    if top is None or top[2] == FULL or found is None:
        return found
    if found in (UNRESOLVED_READ, KB_READ) and _handed_read(_STATE.get("read_raw")):
        # A read of what the command handed the script (`F=knowledge-base/x sh catf.sh`, `catlist.sh list`,
        # `kbcat.sh knowledge-base/x`), or one the gate can't place there: the command's own KB read. It stands in
        # every script around it (_KEEP), since the walk's later records no longer know what was read (review of
        # #840, rounds 2 and 3).
        if not DENIED_IN:
            DENIED_IN.append(top[1])
        return _KEEP + KB_READ
    if not _recordable(found, top[2]):
        return found
    from scout.kb.hook_paths import TOO_MANY

    unfollowed = found in (UNRESOLVED_READ, TOO_MANY) or found.startswith((COMMAND_WORD_FORM, SCRIPT_FORM))
    if DENY_TRACKED_SCRIPT_KB_READS and unfollowed:
        # With tracked scripts' KB reads denied, what the gate can't follow in a script (a command word built at run
        # time, `eval "$(…)"`, a read it can't place) may be one, whether or not its text spells the KB
        # (`eval "$(printf 'cat know%s' ledge-base/…)"`): it is denied, as at the top level (review of #840,
        # round 10).
        return KB_READ
    if found == KB_READ:
        RECORDED_KB_READS.add(top[0])
    else:
        (RECORDED_SCRIPTS if top[2] == OWN else RECORDED_RUN_SCRIPTS).add(top[0])
    return None


def _recordable(found: str, mode: str = OWN) -> bool:
    """What a script's mode records rather than denies. Both: what the gate can't follow (a command word built at
    run time, a glob or substitution as one, a program built at run time, too much to check, a read it can't work
    out). The vault's own script also: its KB reads, a script it runs that the gate can't read, and a write whose
    path the gate can't judge (the coordinator, after the fourth replay). A run-written script's stand: its write
    to a path the gate can't judge may be `.git/hooks`, its unreadable script anything."""
    from scout.kb.hook_paths import TOO_MANY, UNRESOLVED

    if found.startswith(_KEEP) or found in (TOO_SLOW, TOO_MUCH_SCRIPT, TOO_MANY_IN_SCRIPT):
        return False
    if found in (UNRESOLVED_READ, TOO_MANY):
        return True
    if found.startswith(COMMAND_WORD_FORM):
        # A run-written script's command words are judged as the top level's are: a substitution or glob as a
        # program, `eval "$(…)"` and `sh -c "$(…)"` included, stands (review of #840, round 9). So does its
        # computed word (a variable set from a glob, a flag or a modifier, or to two values: `for s in x-*.sh; do
        # "$s"; done`), which may name a script file the gate never reads (review of #840, round 10); only
        # `"$(command -v NAME)"`, or a variable only ever set to it, is guessed at (_run_escape, _cmdv_word).
        return mode == OWN or (found == denied_word("computed") and bool(_STATE.get("cmdv_ok")))
    if found.startswith(GIT_FORM):
        return not _critical_git_form(found)
    if found == PATH_FORM and mode == OWN and _STATE.get("path_arith"):
        # The vault's own script whose arithmetic may reach PATH through a value the gate can't read (`code=$?`,
        # a default from the environment): recorded, as what it can't follow, unless the command handed the script
        # the KB or set its environment (review of #840, round 4). At the top level, and in any other script, it
        # stands.
        return not _handed()
    if found == KB_READ:
        # The vault's own only, and only a read its committed text makes: one a run-written script makes, or one of
        # a path the command handed the script (`with-lock.sh cat knowledge-base/…`), stands (review of #840,
        # round 10).
        return mode == OWN and not DENY_TRACKED_SCRIPT_KB_READS and not _handed_read(_STATE.get("read_raw"))
    return mode == OWN and (found == UNRESOLVED or found.startswith(SCRIPT_FORM))


# Inside a script that records (the vault's own or a run-written one), #817's git allowlist keeps only the forms that
# change which checks run or reach outside the vault (the coordinator, after the fifth replay: the vault's commit
# tooling sets GIT_* around its commits and uses `git mv`); any other form is recorded.
# Subcommands that reach a remote, change git's config or hooks, or rewrite refs or history behind the hooks.
_CRITICAL_GIT_SUBS = frozenset({
    "push", "send-pack", "fetch-pack", "fetch", "pull", "clone", "remote", "ls-remote", "submodule", "send-email",
    "request-pull", "daemon",
    "config", "credential", "hook", "filter-branch", "filter-repo", "replace", "bundle", "archive", "svn", "p4",
    "cvsimport", "cvsexportcommit", "cvsserver", "http-push", "http-fetch", "upload-pack", "receive-pack",
    "update-server-info", "imap-send", "fast-import", "fast-export", "worktree", "sparse-checkout",
})  # fmt: skip
# Options that run a program, read a config of their own, or point git at another repository.
_CRITICAL_GIT_OPTIONS = frozenset({
    "-c", "--config-env", "--exec", "-x", "--upload-pack", "-u", "--receive-pack", "--ext-diff", "--textconv",
    "--filters", "--git-dir", "--work-tree", "--exec-path", "--namespace", "--super-prefix", "--template",
    "--separate-git-dir", "--reference", "--server-option",
})  # fmt: skip
# A git form's reasons that are about which git runs, or a secret: they stand.
_CRITICAL_GIT_REASONS = (
    "PATH set", "a copy of git", "a credential helper", "git's ", "words from", "outside the vault",
    "config runs commands", "holding the vault's history", "ext::",
)  # fmt: skip
# What a set GIT_* (or the command table) changes that matters: where git's repository, config, hooks and helpers
# are, which program it runs for ssh, diffs or a proxy, and what `git` itself is.
_CRITICAL_GIT_ENV = re.compile(
    r"(?<![A-Za-z0-9_])GIT_(?:DIR|WORK_TREE|COMMON_DIR|OBJECT_DIRECTORY|ALTERNATE_OBJECT_DIRECTORIES|EXEC_PATH"
    r"|SSH|SSH_COMMAND|SSH_VARIANT|PROXY_COMMAND|ASKPASS|CONFIG[A-Za-z0-9_]*|EXTERNAL_DIFF|TEMPLATE_DIR"
    r"|ALLOW_PROTOCOL|PROTOCOL_FROM_USER|NAMESPACE|REPLACE_REF_BASE|NO_REPLACE_OBJECTS|GRAFT_FILE)(?![A-Za-z0-9_])"
    r"|(?<![\w/.-])(?:commands|aliases|galiases|saliases|functions|alias|unalias|unhash|enable|disable)(?![\w/.-])"
    r"|(?<![\w/.-])git\s*\(\s*\)|\bfunction\s+\S*git|(?<![\w/.-])exec\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*a"
)


def _critical_git_form(found: str) -> bool:
    """Whether a git form (#817) is one a script that records still may not use (see _CRITICAL_GIT_SUBS)."""
    reason = found[len(GIT_FORM) :].strip().removeprefix("(").removesuffix(")")
    if any(r in reason for r in _CRITICAL_GIT_REASONS):
        return True
    if reason.startswith("GIT_*"):  # what's set: only the variables that move git or run a program count
        return any(_CRITICAL_GIT_ENV.search(masked) or _argv0_set(masked) for _text, masked in _scanned_texts())
    words = reason.removeprefix("git ").split()
    if not words:
        return False
    sub, option = words[0], (words[1].split("=", 1)[0] if len(words) > 1 else "")
    return sub in _CRITICAL_GIT_SUBS or sub.split("=", 1)[0] in _CRITICAL_GIT_OPTIONS or option in _CRITICAL_GIT_OPTIONS


def _refused(why: str) -> str | None:
    """SCRIPT_FORM (with ``why``), or, inside the text of the vault's own script, a record of it (_record)."""
    return _record(f"{SCRIPT_FORM} ({why})")


def _recorder(judge: Callable[[str, str], str | None]) -> Callable[[str, str], str | None]:
    """The gate's read check, as :func:`_record` has it in the text of a script the vault tracks (a copy into the
    KB, "dest", is a write: it stands)."""

    def judged(raw: str, how: str) -> str | None:
        found = judge(raw, how)
        if how == "dest" or found not in (KB_READ, UNRESOLVED_READ):
            return found
        _STATE["read_raw"] = raw  # what was read: one the command handed the script stands (_handed_read)
        try:
            return _record(found)
        finally:
            _STATE["read_raw"] = None

    return judged


def _git_recorder(judge: Callable[[GitRead, str], str | None]) -> Callable[[GitRead, str], str | None]:
    """The gate's git read check (#817), as :func:`_recorder`: a git read of the KB, or one it can't bound, is
    recorded in the vault's own script; the git forms (another repository, a config that runs commands, a pickaxe
    for other readers) stand."""

    def judged(read: GitRead, where: str) -> str | None:
        found = judge(read, where)
        return found if found not in (KB_READ, UNRESOLVED_READ) else _record(found)

    return judged


def _note_write(raw: str, cwd: str, append: bool, content: list[str] | None, *, tree: bool = False) -> None:
    from scout.kb import raw_read

    expanded = raw_read.brace_expand(raw)  # `> tmp/{a,b}.sh` writes both (review of #840, round 10)
    if expanded is None:
        _blind(unplaced=True)
        return
    for value in (v for one in expanded for v in _substitute(_tilde_dirs(one))):
        if not value or value.startswith("/dev/"):
            continue
        found = _script_lookup(_in_folder(value, cwd), "locate")
        if not found:
            _blind(unplaced=True)  # a write the gate can't place may be the script
            continue
        _STATE["writes"] += [
            _Write(_STATE["seq"], one.path, append, content, tree, _path_key(one.path), _inode(one.path))
            for one in found
        ]


def _write_redirects(segment: str) -> list[tuple[str, bool, bool]]:
    """The files ``segment``'s redirects write, each with whether it appends (``>>``) and whether what the command
    prints is what lands there: not for `<>` (it writes over the file's start in place, review of #840 round 9),
    another descriptor than stdout (`2>`, `3>`: `exec 3>f` and a later `>&3`), or `exec` (a descriptor opened for
    the commands after it)."""
    masked = _mask_quoted(segment)
    exec_ = (_tokens(_redirects(segment)[0])[:1] or [""])[0] == "exec"
    out: list[tuple[str, bool, bool]] = []
    for m in _REDIRECT.finditer(masked):
        if ">" not in m[1]:
            continue
        fd = m[0][: m.start(1) - m.start()]
        printed = m[1] in (">", ">>", ">|") and fd in ("", "1", "&") and not exec_
        for word in _tokens(segment[m.start(2) : m.end(2)]):
            if m[1] == ">&" and (word.isdigit() or word == "-"):
                continue  # `2>&1`, `>&-`: a descriptor, no file
            out.append((word, m[1] == ">>", printed))
    return out


def _live(word: str) -> bool:
    """Whether the shell fills in part of a word as its quotes leave it (a `$` or backtick outside single quotes)."""
    return "$" in word or "`" in word


def _written_text(command: list[str], literal: list[str] | None, segment: str, strings: list[str]) -> list[str] | None:
    """What a command prints into the files its redirects write, where it is a literal: ``echo``/``print`` and
    ``printf`` words, ``cat`` of a here-document or here-string, nothing (``: > x``). Each way the shell may print
    it (zsh's echo reads backslash escapes, bash's doesn't); None for anything else."""
    name = _program(command[0]) if command else ":"
    if name in (":", "true") and len(command) <= 1:
        return [""]
    if name == "cat" and all(a.startswith("-") for a in command[1:]):
        bodies: list[tuple[str, bool]] = _STATE["bodies"]
        here = [bodies[int(m[1])] for m in _HD_MARK.finditer(segment) if int(m[1]) < len(bodies)]
        if any(expands and _live(body) for body, expands in here) or any(_live(s) for s in strings):
            return None
        texts = [body for body, _ in here] + [s + "\n" for s in strings]
        return ["".join(texts)] if texts else None
    if literal is None or len(literal) != len(command) or any(_live(w) for w in literal[1:]):
        return None
    args = [_unshield(w) for w in literal[1:]]
    if name in ("echo", "print"):
        while args and re.fullmatch(r"-[neErR]+", args[0]):
            args = args[1:]
        text = " ".join(args)
        return list(dict.fromkeys([text + "\n", _unescape(text) + "\n"]))
    if name == "printf":
        if args[:1] == ["--"]:
            args = args[1:]
        if not args or args[0].startswith("-v"):
            return None
        out = _printf(args[0], args[1:])
        return [out] if out is not None else None
    return None


def _record_script_writes(
    words: list[str], literal_words: list[str], segment: str, strings: list[str], cwd: str, fed: str | None
) -> None:
    """What a segment writes, for the scripts the command runs (see the section's comment)."""
    i = 0
    while i < len(words) and (_ASSIGN_ANY.match(words[i]) or words[i] in _KEYWORDS or _program(words[i]) in _PREFIX):
        i += 1
    command = words[i:]
    literal = literal_words[i:] if len(literal_words) == len(words) else None
    content = _written_text(command, literal, segment, strings)
    for raw, append, printed in _write_redirects(segment):
        _note_write(raw, cwd, append, content if printed else None)
    if _UNKNOWN_READER in words:
        _blind(words[words.index(_UNKNOWN_READER) + 1 :], cwd)  # a program the gate can't name may write anything
        return
    if not command:
        return
    name, args = _program(command[0]), command[1:]
    operands = [a for a in args if not a.startswith("-")]
    if name == "tee":
        for a in operands:
            _note_write(a, cwd, any(f in ("-a", "--append") for f in args), None)
    elif name in _COPIERS:
        for a in _destinations(name, args):
            _note_write(a, cwd, False, None, tree=True)
    elif name in ("sed", "gsed", "perl"):
        flags = [a for a in args if a[:1] == "-"]
        if any(a.startswith(("-i", "--in-place")) or (name == "perl" and "i" in a[1:]) for a in flags):
            for a in operands:
                _note_write(a, cwd, False, None)
        if name == "perl" or any(_SED_WRITE.search(a) for a in operands):
            _blind(args, cwd)  # perl can write any file; sed's `w FILE` writes one
    elif name == "dd":
        for a in args:
            if a.startswith("of="):
                _note_write(a[3:], cwd, False, None)
    elif name in _AWKS:
        if any(">" in a or "system" in a or "|" in a for a in args):
            _blind(args, cwd)
    elif name in _BLIND_WRITERS:
        # An archive unpacks, a fetch saves, make builds: into the folder it runs in, unless told another
        # (`tar -C dir`, `unzip -d dir`, `make -C dir`: that folder is one of its paths then).
        told = any(a in ("-C", "-d", "--directory") or a.startswith("--directory=") for a in args)
        if name == "curl":  # writes where `-o` says, or nowhere (stdout); `-O` saves into the folder it runs in
            told = not any(
                a in ("-O", "--remote-name", "--remote-name-all") or re.fullmatch(r"-[a-zA-Z]*O", a) for a in args
            )
        elif name == "wget":  # into the folder it runs in, unless `-O FILE` or `-P DIR` says where
            told = any(a in ("-O", "-P", "--output-document", "--directory-prefix") for a in args) or any(
                a.startswith(("--output-document=", "--directory-prefix=")) for a in args
            )
        # A fetch is handed only the paths it saves to (`curl -T . url` uploads stdin: no write of the folder).
        fetch = name in ("curl", "wget")
        outputs = _fetch_outputs(name, args) if fetch else args
        _blind(outputs, cwd, here=not told, shallow=fetch, exact=fetch and _fetch_exact(name, args, outputs))
    elif name == "git":
        git = _git_words(command)
        sub = next((w for w in (git or []) if not w.startswith("-")), None)
        runs = any(a.split("=", 1)[0] in _GIT_PROGRAM_OPTIONS for a in git or [])
        if (
            git is None
            or sub is None
            or sub in _GIT_WRITERS
            or runs
            or any(a.startswith(("-o", "--output")) for a in git)
        ):
            _blind(args, cwd, here=True)  # a checkout, reset or merge writes the whole worktree
    elif _INTERPRETER.match(name):
        programs = _interpreter_programs(command, segment, strings, fed)
        if not programs and _trusted_program_file(args, cwd):
            return  # Scout's own program (`python3 <plugin>/scripts/x.py`): it writes nothing the gate doesn't know
        if not programs or any(_program_writes(p) for p in programs):
            _blind(args, cwd)  # a program from a file, or one that writes: any file may be the script


def _trusted_program_file(args: list[str], cwd: str) -> bool:
    """Whether an interpreter's program file (its first operand) is one of Scout's own: a plugin file, or one the
    plugin installs in the vault unchanged (scout.kb.trusted_scripts, #824)."""
    operand = next((a for a in args if not a.startswith("-")), None)
    base = _STATE.get("session_cwd") or ""
    if operand is None or _dynamic(operand) or not base or cwd.startswith(("$", "~")):
        return False
    from pathlib import Path

    from scout.kb.trusted_scripts import trusted_script

    path = operand if operand.startswith("/") else os.path.join(base, cwd, operand)
    try:
        return trusted_script(path, Path(base), os.environ)
    except Exception:  # noqa: BLE001 - a check that fails trusts nothing
        return False


def _fetch_exact(name: str, args: list[str], outputs: list[str]) -> bool:
    """Whether a fetch writes only the paths its words name: no config file (`curl -K`), no name the server picks
    (`-J`), no `#N` taken from a URL glob, no URL list (`wget -i`), and literal output paths."""
    if any(_dynamic(o) or re.search(r"#\d", o) for o in outputs):
        return False
    if name == "curl":
        return not any(
            a in ("-K", "--config", "-J", "--remote-header-name") or re.fullmatch(r"-[a-zA-Z]*[KJ][a-zA-Z]*", a)
            for a in args
        )
    return not any(
        a in ("-i", "--input-file") or a.startswith("--input-file=") or re.fullmatch(r"-[a-zA-Z]*i", a) for a in args
    )


def _fetch_outputs(name: str, args: list[str]) -> list[str]:
    """The paths curl or wget saves to: curl's `-o FILE`/`--output` and `--output-dir`, wget's `-O FILE` and
    `-P DIR` (also glued, `=`-joined and at the end of a cluster: `-sSLo FILE`)."""
    short, long_ = (
        ("o", ("--output", "--output-dir")) if name == "curl" else ("OP", ("--output-document", "--directory-prefix"))
    )
    out: list[str] = []
    for k, a in enumerate(args):
        value = args[k + 1] if k + 1 < len(args) else ""
        if a in long_:
            out.append(value)
        elif a.startswith(tuple(f"{opt}=" for opt in long_)):
            out.append(a.split("=", 1)[1])
        elif re.fullmatch(rf"-[a-zA-Z]*[{short}]", a):
            out.append(value)
        elif re.fullmatch(rf"-[{short}].+", a):
            out.append(a[2:])
    return [o for o in out if o]


def _shell_operand(args: list[str], shell: str) -> tuple[int | None, bool]:
    """Where a shell's script file is among its words (no ``-c``), and whether it reads its stdin instead."""
    j, values = 0, 0
    while j < len(args):
        a = args[j]
        if values:
            values -= 1
            j += 1
            continue
        if a == "--":
            j += 1
            break
        if a == "-":
            return None, True
        if a in ("--rcfile", "--init-file", "--emulate"):
            j += 2
            continue
        if a.startswith("--"):
            j += 1
            continue
        if a.startswith(("-", "+")) and len(a) > 1:
            if a[0] == "-" and "s" in a[1:]:
                return None, True
            values = sum(ch in ("o" if shell == "zsh" else "oO") for ch in a[1:])
            j += 1
            continue
        break
    return (j, False) if j < len(args) else (None, False)


def _covers(write: _Write, path: str) -> bool:
    """Whether ``write`` writes the file at ``path``: the same path however spelled (case, Unicode form, a symlink
    or a symlinked folder on the way), the same file under another name (a hard link), or one below a copy's
    target."""
    if write.path == path or (write.tree and path.startswith(write.path.rstrip("/") + "/")):
        return True
    key = _path_key(path)
    if write.key and (write.key == key or (write.tree and key.startswith(write.key.rstrip("/") + "/"))):
        return True
    return write.inode is not None and write.inode == _inode(path)


def _misplaced(write: _Write, path: str) -> bool:
    """Whether ``write`` may be the file at ``path`` though the gate placed it elsewhere: the same name in another
    folder (a `cd` in a subshell or a `{ }` group the walk doesn't follow for writes; review of #840, round 10)."""
    from scout.kb.raw_read import fold

    return not write.tree and fold(os.path.basename(write.path)) == fold(os.path.basename(path))


def _script_texts(script: Script) -> list[str] | None:
    """The text ``script`` runs: what is on disk, with what the command wrote into it before it runs (from its last
    write that replaces it, adding each append). None when one of those writes isn't a literal."""
    seq = _STATE["seq"]
    writes: list[_Write] = _STATE["writes"]
    before = [w for w in writes if w.seq < seq]
    earlier = [w for w in before if _covers(w, script.path)]
    if any(_misplaced(w, script.path) for w in before if w not in earlier):
        return None  # written under its name somewhere the gate placed apart from it: not one it can place
    if script.missing and ((before and not earlier) or any(b.seq < seq for b in _STATE["blind"]) or _STATE["links"]):
        # Not there when judged, and the command writes or links first, though not this path in words the gate
        # follows: a write it placed elsewhere (or couldn't place) may make it. Refused, never judged as missing
        # (review of #840, round 10). Its own literal write first (`printf … > x.sh; sh x.sh`) is judged as written.
        return None
    if before and _STATE["links"]:
        return None  # a link the command makes may be another name for it (a hard link, a symlinked folder)
    start = max((k for k, w in enumerate(earlier) if not w.append), default=None)
    if start is not None and earlier[start].tree:
        return None
    texts = [script.text or ""] if start is None else earlier[start].content
    for w in earlier if start is None else earlier[start + 1 :]:
        if texts is None or w.content is None or w.tree:
            return None
        texts = [a + b for a in texts for b in w.content][:4]
    return texts


# The per-command budgets a script's text gets afresh (it is a program of its own).
_SCRIPT_BUDGETS = ("checked", "secrets", "reads", "literal", "calls", "call_bytes")


# A script's own path in its text: `$0` (zsh's in a sourced file too), bash's `$BASH_SOURCE`, and the folder forms
# `${0%/*}`, zsh's `${0:A:h}` / `${0:h}` (`${0:A}` is the path).
_SELF_REF = re.compile(
    r'(")?\$(?:\{BASH_SOURCE(?:\[0\])?\}|BASH_SOURCE(?![\w\[])|\{0\}|0(?![:\[])|\{0(%/\*|:[aA]:h|:h|:[aA])\})(?(1)")'
)


def _put_self(text: str, path: str) -> str:
    """``text`` with the script's own path (and its folder) put in for `$0`, `$BASH_SOURCE`, `${0%/*}`, `${0:A:h}`:
    `source "$(dirname "$0")/lib.sh"` sources the file beside it, and `cat "$(dirname "$0")/../knowledge-base/x"`
    reads the KB (review of #840, round 2). Inside a function too: bash keeps `$0` the script's there."""

    def one(m: re.Match[str]) -> str:
        how = m[2]
        value = path if how is None or how in (":a", ":A") else os.path.dirname(path) or "."
        # A plain path goes in as it is, inside quotes too (`"${0%/*}/lib.sh"`); any other is quoted on its own.
        return value if _PLAIN_PATH.fullmatch(value) and m[1] is None else _arg_text(value)

    return _SELF_REF.sub(one, text)


# `$(dirname WORD)`, and `$(cd "$(dirname WORD)" && pwd)`, of a literal word: its folder.
_DIRNAME_BODY = re.compile(
    r"\s*(?:dirname\s+(?:--\s+)?(?P<a>[^\s;&|<>()`$]+)"
    r'|cd\s+(?:-P\s+)?"?\$\(\s*dirname\s+(?:--\s+)?(?P<b>[^\s;&|<>()`$]+)\s*\)"?\s*&&\s*pwd(?:\s+-P)?)\s*'
)


def _dirname_output(body: str) -> str | None:
    """What `$(dirname x)` (or `$(cd "$(dirname x)" && pwd)`) prints for a literal ``x``: its folder. None for
    anything else."""
    m = _DIRNAME_BODY.fullmatch(body)
    if m is None:
        return None
    words = _tokens(m["a"] or m["b"])
    if len(words) != 1 or _dynamic(words[0]):
        return None
    folder = os.path.dirname(_unshield(words[0]).rstrip("/")) or "."
    return folder if _PLAIN_PATH.fullmatch(folder) else None


def _put_script_args(text: str, name: str, args: list[str]) -> str:
    """A script's text with its arguments put in for `$1`…, outside the functions it defines: a function's `$1` is
    its call's argument, put in when the call is judged (_call_escape). (Putting the script's in there too left
    `put() { echo x > "$1"; }; put .git/hooks/pre-commit` unjudged: the replay of #840.)"""
    out, at = [], 0
    for start, end, _mode in sorted(_function_spans(text)):
        if start < at:
            continue  # a function inside another: its outer body is kept whole
        out += [_put_args(text[at:start], name, args), text[start:end]]
        at = end
    return "".join([*out, _put_args(text[at:], name, args)])


# A folder the gate can't tell (a sourced script's walks end in different ones): a read relative to it is a read of a
# path the gate can't work out.
_UNKNOWN_CWD = "$__scout_cwd__/"
# A word in a script's text that moves its shell, and the one form of it whose folder the gate follows: a line that
# is a lone `cd DIR`.
_DIR_CHANGE = re.compile(r"(?<![\w./-])(cd|pushd|popd)(?![\w.-])")
_PLAIN_CD_LINE = re.compile(r"[ \t]*cd[ \t]+[^;&|()<>`$\n]+?[ \t]*")
# A folder on the shell's stack (`cd ~1`, `cat ~-2/x`).
_DIR_STACK = re.compile(r"~[+-]?[0-9]+(?:/|$)")


def _line_end(text: str, at: int) -> int:
    end = text.find("\n", at)
    return len(text) if end < 0 else end


def _script_text_escape(
    text: str,
    name: str,
    args: list[str],
    cwd: str,
    depth: int,
    *,
    mode: str = FULL,
    why: str = "",
    sourced: bool = False,
    hands_kb: tuple[str, ...] = (),
) -> str | None:
    """A script's text judged as part of the command, run from the folder ``cwd`` with ``args`` for ``$1``…: as a
    function's body is (_call_escape), each shift of the arguments too. The text gets the path and call budgets
    afresh. ``mode`` (OWN, RUN_WRITTEN, FULL) says what of the text is recorded rather than denied (_record);
    everything else it does is judged as ever. ``why`` says what the script is, for a deny's first line."""
    text = _put_self(text, name)
    own = _sets_args(text)
    fixed = None if own else _fixed_shift(text)
    if fixed is not None:
        shifts: range = range(min(fixed[1], len(args)), min(fixed[1], len(args)) + 1)
    else:
        shifts = range(len(args) + 1) if _SHIFTS.search(text) and not own else range(1)
    results: list[str | None] = []
    saved = {key: _STATE[key] for key in _SCRIPT_BUDGETS}
    flags = (_STATE["unparsed"], _STATE["capped"])
    handed, _STATE["handed"] = _STATE.get("handed", 0), 0  # its text is a file's, whatever ran the script
    repeats = _STATE.get("repeats", False)  # a loop in its text doesn't run the script again
    # A script inside another is judged by its own mode, whatever the outer one's.
    from scout.kb.raw_read import KB_PATH

    _STATE["recording"].append((name, why or "a script judged in full", mode, bool(KB_PATH.search(text))))
    # A Python virtual environment's activate script, sourced: judged in full like any other, but the PATH it sets
    # (its own `bin/`) isn't one the bare-word PATH rule (#879) follows, inside it or after it, as main never read it
    # (review of #840, round 3: `source .venv/bin/activate && python3 -m pytest` stays a run's ordinary command).
    venv = sourced and os.path.basename(name).startswith("activate") and bool(_VENV_ACTIVATE.search(text))
    if venv:
        _STATE["path_words_off"] = _STATE.get("path_words_off", 0) + 1
    # The script an upgrade works out a kept verdict for: its arguments are any the command may hand it (inert
    # ones: _cached_verdict), so its positional parameters stay unfilled.
    building = CACHE_BUILD is not None and name == CACHE_BUILD["entry"]
    filled = not own and _substitutable(text) and not building
    from scout.kb.raw_read import fold

    handed_kb = tuple(hands_kb) + tuple(fold(_unshield(a)) for a in args if filled and KB_PATH.search(" " + a))
    _STATE["handed_kb"].append(handed_kb)
    # What a script run in its own shell sets (GIT_*, PATH) ends with it: #817's scans of the texts that follow
    # don't read its text (_scanned_texts). A sourced one's settings stay, and so does its text.
    texts_at = len(_STATE["texts"])
    ends: list[str | None] = []  # the folder each walk of its text leaves the shell in
    try:
        for k in shifts:
            _STATE["scripts"] += 1
            if _STATE["scripts"] > MAX_SCRIPTS:
                return TOO_MANY_IN_SCRIPT
            _STATE["script_bytes"] += len(text)
            if _STATE["script_bytes"] > MAX_SCRIPT_BYTES:
                # Refused in every mode: the vault's own recorded unread would switch judging off for the scripts
                # that follow it, and for its own end (review of #840, round 10).
                return TOO_MUCH_SCRIPT
            _STATE.update({key: 0 for key in _SCRIPT_BUDGETS})
            body = text
            if filled:
                body = (
                    _put_script_args(text[: fixed[0]], name, args) + _put_script_args(text[fixed[0] :], name, args[k:])
                    if fixed is not None
                    else _put_script_args(text, name, args[k:])
                )
            body = f"cd {shlex.quote(cwd)}\n{body}" if cwd else body
            RESOLVED.append(body)  # for the gate's text check (raw_read) too: it records a tracked script's reads
            # A KB path the command handed it is judged as the command's own read: never recorded.
            whole = HANDED_ALL in handed_kb  # judged as the command's own text when all of it may be
            RESOLVED_WHY[len(RESOLVED) - 1] = (why or "a script judged in full", FULL if whole else mode, name)
            _STATE["end_cwd"] = None
            results.append(_run_escape(body, depth + 1))
            ends.append(_STATE.get("end_cwd"))
            if results[-1] is None and _input_arithmetic(body):
                # A value from input (a file, a command's output, `read`) read as arithmetic: the shell runs what it
                # holds (`a[$(cat knowledge-base/x)]`), whatever the script is (review of #840, round 6).
                results[-1] = _KEEP + f"{SCRIPT_FORM} (a value from a file or a command read as arithmetic)"
        moves = list(_DIR_CHANGE.finditer(text))
        if sourced and (moves or any(end is None or end != (cwd or "") for end in ends)):
            # It runs in the caller's shell: a `cd` in it moves the commands after it (`cd knowledge-base` in the file,
            # `cat people.md` after). Where its shifts or texts end in different folders, the folder is unknown; so
            # is it where a `cd` is in a function (called later), a condition or a list, and the stack after a
            # `pushd`. Only a plain `cd` line leaves a folder the gate knows, and `cd -` after more than one is
            # unknown too (review of #840, round 10).
            spans = _function_spans(text)
            plain = all(
                _PLAIN_CD_LINE.fullmatch(text[text.rfind("\n", 0, m.start()) + 1 : _line_end(text, m.end())])
                and not any(a <= m.start() < b for a, b, _how in spans)
                for m in moves
            )
            known = plain and len(set(ends)) == 1 and ends[0] is not None
            _STATE["sourced_cwd"] = (depth, ends[0] if known else _UNKNOWN_CWD, len(moves) > 1 or not known)
            if any(m[1] in ("pushd", "popd") for m in moves):
                _STATE["dirs_unknown"] = True
    finally:
        _STATE.update(saved, handed=handed, repeats=repeats)
        _STATE["recording"].pop()
        _STATE["handed_kb"].pop()
        if not sourced or venv:
            del _STATE["texts"][texts_at:]
        if venv:
            _STATE["path_words_off"] -= 1
        if mode != FULL and (_STATE["unparsed"], _STATE["capped"]) != flags:
            # A guess the gate made in a script that records: recorded, as what it can't follow
            (RECORDED_SCRIPTS if mode == OWN else RECORDED_RUN_SCRIPTS).add(name)
            _STATE["unparsed"], _STATE["capped"] = flags
    return _merge(results)


# A word's run-time parts (a variable, a substitution's placeholder): the literal end after the last is what it may
# still say.
_RUN_TIME_PART = re.compile(r"\$\{?[A-Za-z0-9_]+\}?|`")


def _may_name_changed(value: str, cwd: str, how: str) -> bool:
    """Whether a script path the gate can't work out may name a file the vault doesn't have as committed: its
    literal end (`…/lib.sh`, `…/../tmp/job.sh`), from the folder of the script whose text the walk is in and from
    the shell's, names one that is edited or untracked."""
    parts = list(_RUN_TIME_PART.finditer(value))
    end = value[parts[-1].end() :].lstrip("/") if parts else value
    if not end or _dynamic(end) or _GLOB_CHARS.search(end):
        return False
    top = _top()
    folders = [os.path.dirname(top[0])] if top is not None else []
    places = [os.path.join(folder, end) for folder in folders] + [_in_folder(end, cwd)]
    for place in dict.fromkeys(places):
        for script in _script_lookup(place, how) or []:
            if not (script.missing or script.trusted or script.tracked):
                return True
    return False


# A name a script's text reads from the environment (`$X`, `${X:-…}`, `${X}`).
_ENV_NAME_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
# Names that change how a shell or a program runs, whatever a script's text names: a command that sets one walks the
# script live.
_RUN_CHANGING_NAMES = frozenset({
    "PATH", "path", "FPATH", "fpath", "CDPATH", "cdpath", "BASH_ENV", "ENV", "ZDOTDIR", "IFS", "HOME", "SHELLOPTS",
    "BASHOPTS", "GLOBIGNORE", "PS4", "PROMPT_COMMAND", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "PERL5LIB",
    "PERL5OPT", "PERLLIB", "RUBYOPT", "RUBYLIB", "NODE_OPTIONS", "NODE_PATH", "TMPDIR", "OLDPWD", "PWD",
})  # fmt: skip
_RUN_CHANGING_PREFIXES = ("GIT_", "SCOUT_", "LD_", "DYLD_", "CLAUDE_", "XDG_")
# An argument a kept verdict holds for: a plain word (a flag, a mode, a number, a date).
_INERT_ARG = re.compile(r"[A-Za-z0-9_.,:=+%@-]*")


def _inert(arg: str, cwd: str) -> bool:
    """Whether a script's argument can't change what its walk saw: a plain word that isn't a path (or a file there),
    the KB's name, a git subcommand or option that matters, a shell or interpreter, or a program option."""
    from scout.kb import raw_read

    word = _unshield(arg)
    if not _INERT_ARG.fullmatch(word) or word.startswith(("-c", "-e")) or _dynamic(arg):
        return False
    folded = raw_read.fold(word)
    if raw_read._names_kb(folded) or raw_read._glob_names_kb(folded) or "knowledge" in folded:
        return False
    if word in _CRITICAL_GIT_SUBS or word.split("=", 1)[0] in _CRITICAL_GIT_OPTIONS:
        return False
    if word in _SHELLS or _INTERPRETER.match(word) or word in ("eval", "exec", "source", "."):
        return False
    base = _STATE.get("session_cwd") or ""
    return not (base and word not in ("", ".", "..") and os.path.lexists(os.path.join(base, cwd, word)))


def _cached_verdict(path: str, args: list[str], cwd: str, hands_kb: tuple[str, ...], stdin_free: bool) -> bool:
    """Whether a kept verdict (scout.kb.script_verdicts) stands for the vault's own script at ``path``, here: its
    arguments are inert, the command hands it no KB, no stdin and none of the environment it reads, it runs from the
    vault's top, and every file its walk read is still the vault's own and unchanged. Then what the walk recorded
    is recorded, and what it writes is noted for the scripts after it. Any doubt is a live walk."""
    from pathlib import Path

    from scout.kb import script_verdicts

    base = _STATE.get("session_cwd") or ""
    if _STATE.get("no_cache") or CACHE_BUILD is not None or not base or cwd or hands_kb or not stdin_free:
        return False
    if _FED in args:
        return False
    if not all(_inert(a, cwd) for a in args):
        return False
    vault = Path(base)
    try:
        rel = Path(path).resolve().relative_to(vault.resolve()).as_posix()
    except (OSError, ValueError):
        return False
    entry = script_verdicts.lookup(vault, rel)
    if entry is None:
        return False
    set_here = set(_STATE["vars"]) | set(_STATE["exported"]) | set(_STATE.get("prefix_names", ()))
    if set_here & (entry.env | _RUN_CHANGING_NAMES) or any(n.startswith(_RUN_CHANGING_PREFIXES) for n in set_here):
        return False

    def own(target: Path) -> bool:
        found = _script_lookup(str(target), "run")
        return bool(found) and all(s.tracked and not s.missing for s in found or [])

    if not script_verdicts.deps_unchanged(vault, entry, own):
        return False
    CACHED_CATEGORIES.update(entry.categories)
    CACHED_TRACKED[0] += entry.tracked_reads
    RECORDED_SCRIPTS.update(entry.recorded)
    seq = _STATE["seq"]
    home = vault.resolve()
    _STATE["cache_hits"].append((seq, [str(home / rel) for rel, _blob in entry.deps]))
    for write in entry.writes:
        _STATE["writes"].append(_Write(seq, write, False, None, False, _path_key(write), _inode(write)))
    for targets in entry.blind:
        _STATE["blind"].append(_Blind(seq, True, tuple(targets)))
    return True


def _cache_spoiled() -> bool:
    """Whether the command writes, links or hands a program the gate can't follow a file a kept verdict's walk read
    (_cached_verdict), anywhere in it: then that verdict can't stand for the walk."""
    hits: list[tuple[int, list[str]]] = _STATE["cache_hits"]
    if not hits:
        return False
    if _STATE.get("made_links") or _STATE.get("links") or _STATE.get("opaque_trees"):
        return True  # a link may be another name for one of them
    replayed = {seq for seq, _deps in hits}
    deps = [dep for _seq, paths in hits for dep in paths]
    writes: list[_Write] = _STATE["writes"]
    for w in writes:
        if w.seq in replayed:
            continue  # the kept walk's own writes
        if any(_covers(w, dep) or _misplaced(w, dep) for dep in deps):
            return True
    blind: list[_Blind] = _STATE["blind"]
    for b in blind:
        if b.seq in replayed:
            continue
        if b.unplaced:
            return True
        for dep in deps:
            for t in b.targets:
                near = os.path.dirname(dep) == t.rstrip("/") if b.shallow else dep.startswith(t.rstrip("/") + "/")
                if dep == t or near:
                    return True
    return False


def _run_script(
    operand: str,
    args: list[str],
    how: str,
    cwd: str,
    depth: int,
    *,
    hands_kb: tuple[str, ...] = (),
    stdin_free: bool = False,
) -> str | None:
    if "{}" in operand:
        return _refused("find's or xargs's input")
    for value in _substitute(_tilde_dirs(operand)):
        scripts = _script_lookup(_in_folder(value, cwd), how)
        if scripts is None:
            if _recording() is not None and _may_name_changed(value, cwd, how):
                # In the vault's own script (or a run-written one), a path built at run time is recorded, unless a
                # file it may name (its literal end, from the script's folder or the shell's) is one this run
                # changed or added: the run edits `lib.sh`, then runs the script that sources it (review of #840,
                # round 2).
                return _KEEP + f"{SCRIPT_FORM} (a path the gate can't work out, and a file it may be was changed)"
            found = _refused("a path the gate can't work out")
            if found is not None:
                return found
            continue
        for script in scripts:
            if script.trusted:
                # Scout's own (a runner script, a plugin file): unless this command writes it first, a copy of a
                # folder over it included, or a writer the gate can't follow is handed its folder (review of #840,
                # round 10). What is written after it runs is judged at the end (_script_writes_escape).
                writes_: list[_Write] = _STATE["writes"]
                if any(w.seq < _STATE["seq"] and _covers(w, script.path) for w in writes_):
                    refused = f"{SCRIPT_FORM} (Scout's own script, written by this command first)"
                    return _KEEP + refused if _recording() is not None else refused
                if not script.protected:  # a path no run may write (an enforced runner, a plugin file) can't change
                    _STATE["script_runs"].append(_Run(_STATE["seq"], script.path, False, _STATE["seq"], vault=True))
                continue
            if script.missing and script.protected:
                continue  # a path no run may write: nothing a run put there
            if script.other:
                if not script.binary:
                    _blind(args, cwd)  # another interpreter's script: what it writes may be a script run later
                continue
            if script.unreadable:
                found = _refused("a pipe, a device, a folder or too big")
                if found is not None:
                    return found
                continue
            texts = _script_texts(script)
            if texts is None:  # written in the same command by something the gate can't follow
                refused = f"{SCRIPT_FORM} (written by this command, not as a literal)"
                return _KEEP + refused if _recording() is not None else refused  # stands in a tracked script too
            # The vault's own script, unless the command writes it first: then it is judged as any other.
            writes: list[_Write] = _STATE["writes"]
            written = any(w.seq < _STATE["seq"] and _covers(w, script.path) for w in writes)
            tracked = script.tracked and not written
            from scout.kb.script_files import RUN_COMMITTED, TRACKED

            if tracked:
                mode, why = OWN, TRACKED
            elif written:
                mode, why = FULL, "written by this command"
            else:
                mode, why = (RUN_WRITTEN if script.why == RUN_COMMITTED else FULL), script.why
            run = _Run(_STATE["seq"], script.path, tracked, vault=mode in (OWN, RUN_WRITTEN))
            _STATE["script_runs"].append(run)
            if CACHE_BUILD is not None:
                CACHE_BUILD["deps"].append(script.path)
                CACHE_BUILD["env"].update(m[1] for text in texts for m in _ENV_NAME_REF.finditer(text))
            if mode == OWN and how in ("run", "word") and _cached_verdict(script.path, args, cwd, hands_kb, stdin_free):
                run.end = _STATE["seq"]
                continue  # a kept verdict (scout.kb.script_verdicts) stands for its walk
            try:
                for text in texts:
                    found = _script_text_escape(
                        text,
                        script.path,
                        args,
                        cwd,
                        depth,
                        mode=mode,
                        why=why,
                        sourced=how == "source",
                        hands_kb=hands_kb,
                    )
                    if found is not None:
                        # What a script's text left standing stands in the script that ran it too (_KEEP).
                        keep = _recording() is not None and found not in ("env", "detach")
                        return _KEEP + found if keep and not found.startswith(_KEEP) else found
            finally:
                run.end = _STATE["seq"]
    return None


# What a starting shell sources before its own commands: the files bash's BASH_ENV and sh's ENV name, and the ones
# in zsh's ZDOTDIR (review of #840, round 2). Each is judged as a script the command sources.
_STARTUP_FILE_VARS = ("BASH_ENV", "ENV")
_ZDOTDIR_FILES = (".zshenv", ".zprofile", ".zshrc", ".zlogin")
# A shell's options that name a startup file to source.
_RC_OPTIONS = ("--rcfile", "--init-file")


def _startup_files(words: list[str], at: int) -> list[str] | None:
    """The startup files the shell at ``words[at]`` sources, from its prefix assignments (`BASH_ENV=x bash …`), the
    variables the command set before it (`export ZDOTDIR=d; zsh -c …`) and its `--rcfile`/`--init-file`; None when
    one is set to a value the gate can't work out."""
    values: dict[str, list[str]] = {}
    for name in (*_STARTUP_FILE_VARS, "ZDOTDIR"):
        held = _STATE["vars"].get(name)
        if held is not None:
            values[name] = list(held)
    for w in words[:at]:
        assigned = _ASSIGN.match(w)
        if assigned is not None and assigned[1] in values.keys() | {*_STARTUP_FILE_VARS, "ZDOTDIR"}:
            values[assigned[1]] = _substitute(w[assigned.end() :])
    files: list[str] = []
    for name, held in values.items():
        for value in held:
            value = _unshield(value).strip("\"'")
            if not value:
                continue
            if _dynamic(value):
                return None
            files += [value] if name != "ZDOTDIR" else [value.rstrip("/") + "/" + f for f in _ZDOTDIR_FILES]
    args = words[at + 1 :]
    for k, a in enumerate(args):
        if a in _RC_OPTIONS and k + 1 < len(args):
            files.append(args[k + 1])
        elif a.startswith(tuple(o + "=" for o in _RC_OPTIONS)):
            files.append(a.split("=", 1)[1])
    return files


def _plain_head(words: list[str]) -> int:
    """The index of the program _words_escape judges in ``words``: past assignments, keywords and prefixes."""
    k = 0
    while k < len(words) and (_ASSIGN.match(words[k]) or words[k] in _KEYWORDS):
        k += 1
    while k < len(words) and _program(words[k]) in _PREFIX:
        k += 1
    return k


_MAKES = frozenset({"make", "gmake", "bmake"})


def _makefile_escape(args: list[str], cwd: str) -> str | None:
    """make runs its makefile's recipes as shell commands: a makefile the vault doesn't have as committed (an edited
    or untracked one, `make -f tmp/mk`) is refused, since the gate doesn't read make's language (review of #840,
    round 2). Without `-f`, the one make picks in its folder (`-C dir`)."""
    files: list[str] = []
    folder = cwd
    k = 0
    while k < len(args):
        a = args[k]
        value = args[k + 1] if k + 1 < len(args) else ""
        if a in ("-f", "--file", "--makefile"):
            files.append(value)
            k += 2
            continue
        if a.startswith(("--file=", "--makefile=")):
            files.append(a.split("=", 1)[1])
        elif re.fullmatch(r"-f.+", a):
            files.append(a[2:])
        elif a in ("-C", "--directory"):
            folder = _in_folder(value.rstrip("/") + "/", cwd)
            k += 2
            continue
        elif a.startswith("--directory="):
            folder = _in_folder(a.split("=", 1)[1].rstrip("/") + "/", cwd)
        k += 1
    if not files:
        files = [next((f for f in ("GNUmakefile", "makefile", "Makefile") if _found_file(f, folder)), "Makefile")]
    for one in files:
        for value in _substitute(one):
            scripts = _script_lookup(_in_folder(value, folder), "source")
            if scripts is None:
                return _refused("a makefile the gate can't work out")
            from scout.kb.script_files import RUN_COMMITTED

            for script in scripts:
                if not (script.missing or script.trusted or script.tracked or script.why == RUN_COMMITTED):
                    return _refused("a makefile the vault doesn't have as committed")
    return None


def _found_file(name: str, folder: str) -> bool:
    """Whether ``folder`` holds a file named exactly ``name``: make looks for `GNUmakefile`, `makefile` and
    `Makefile` by name, and a case-insensitive disk would answer `makefile` with `Makefile` (which git, matching
    case, then calls untracked)."""
    base = _STATE.get("session_cwd") or ""
    if not base or folder.startswith(("$", "~")):
        scripts = _script_lookup(_in_folder(name, folder), "source")
        return bool(scripts) and not any(s.missing for s in scripts or [])
    where = folder if folder.startswith("/") else os.path.join(base, folder)
    try:
        return name in os.listdir(where)
    except OSError:
        return False


def _hands_kb(before: list[str], args: list[str], reads: list[str], strings: list[str], cwd: str) -> tuple[str, ...]:
    """What of the KB the command hands a script, read the way the top-level check reads it (review of #840, round
    2), for _handed_read: HANDED_ALL when it runs in a KB folder, a small file it is handed (an argument or its
    stdin) lists a KB path, or its arguments, run as a command, read the KB (`wrap.sh grep -rn x .`, `wrap.sh xargs
    cat < list`); else each argument, here-string or variable (set in front of it, `F=knowledge-base/x sh s.sh`, or
    exported) that names the KB in any letter case or Unicode form or as a glob, folded, with "$NAME" for each such
    variable; () when it hands none."""
    from scout.kb import raw_read

    def names(text: str) -> bool:
        folded = raw_read.fold(text)
        return raw_read._names_kb(folded) or raw_read._glob_names_kb(folded)

    if cwd and names(cwd):
        return (HANDED_ALL,)
    named: list[str] = []
    assigned = [tuple(w.split("=", 1)) for w in before if _ASSIGN.match(w)]
    assigned += [(name, v) for name in _STATE["exported"] for v in _STATE["vars"].get(name, [])]
    for name, value in assigned:
        if names(value):
            named += [raw_read.fold(_unshield(value)), "$" + name]
    named += [raw_read.fold(_unshield(v)) for v in [*args, *strings] if names(v)]
    # and each KB path inside one (`wrap.sh trap 'cat knowledge-base/x' EXIT` hands `knowledge-base/x`)
    named += [raw_read.fold(_unshield(t)) for v in [*args, *strings] for t in _tokens(v) if t != v and names(t)]
    base = _STATE.get("session_cwd") or ""
    for one in [*args, *reads][:16]:
        if _dynamic(one) or one.startswith("-") or not base:
            continue
        path = one if one.startswith("/") else os.path.join(base, cwd, one)
        try:
            with open(path, "rb") as f:
                head = f.read(64 * 1024).decode("utf-8", "replace") if os.path.isfile(path) else ""
        except OSError:
            continue
        if names(head):
            return (HANDED_ALL,)
    if strings and named:
        return (HANDED_ALL,)  # a here-string naming the KB is the script's stdin: whatever reads it reads that
    if args and base:
        # The way the gate's text check reads a command: a recursive read that reaches the KB (`grep -rn x .`).
        text = " ".join(shlex.quote(_unshield(a)) for a in args)
        here = os.path.normpath(os.path.join(base, cwd)) if not cwd.startswith("$") else base
        if raw_read.raw_kb_read(text, cwd=here, vault=base):
            return (HANDED_ALL,)
    if args and _KB_READ is not None:
        _STATE["recording"].append(("", "", FULL, False))  # judged as the command's own: nothing recorded
        _STATE["handed_kb"].append(())
        try:
            if _kb_read(args, reads, cwd, None) is not None:
                return (HANDED_ALL,)
        finally:
            _STATE["recording"].pop()
            _STATE["handed_kb"].pop()
    return tuple(dict.fromkeys(named))


def _script_escape(
    words: list[str],
    cwd: str,
    depth: int,
    reads: list[str] | None = None,
    strings: list[str] | None = None,
    pipe_in: str | None = None,
) -> str | None:
    """The scripts a segment runs or sources (see the section's comment), each judged as part of the command."""
    words = _split_env_strings(words)  # `env -S 'sh x.sh'` runs `sh x.sh`
    fed = False  # after xargs, or as find's -exec: the script's arguments, or the script itself, are its input
    for i in _command_word_indexes(words):
        word, name = words[i], _program(words[i])
        fed = fed or (i > 0 and words[i - 1] in _FIND_EXEC)
        if name in _SHELLS:
            startup = _startup_files(words, i)
            if startup is None:
                found = _refused("a startup file the gate can't work out")
                if found is not None:
                    return found
            for one in startup or []:
                found = _run_script(one, [], "source", cwd, depth)
                if found is not None:
                    return found
        if word in (".", "source") or name == "source":
            rest = words[i + 1 :]
            rest = rest[1:] if rest[:1] == ["--"] else rest
            if not rest:
                continue
            operand, args, how = rest[0], rest[1:], "source"
        elif name in _SHELLS:
            program = _bound_script(words[i + 1 :], name)
            if program is not None:
                # `sh -c '…'`: its program is judged as a command, by _plain_escape where the shell is the segment's
                # own program; one xargs, find -exec or another launcher starts (`xargs -n1 sh -c '…'`) is walked
                # here, for the scripts it runs and the files it writes (review of #840, round 2).
                if i != _plain_head(words):
                    found = _run_escape(program, depth + 1)
                    if found is not None:
                        return found
                continue
            at, stdin = _shell_operand(words[i + 1 :], name)
            if at is None and reads and not fed:
                # `sh < x.sh`, `bash -s -- a b < x.sh`: the file it reads is the script it runs (review of #840,
                # round 2).
                rest = words[i + 1 :]
                given = rest[rest.index("--") + 1 :] if "--" in rest else []
                for one in (r for r in reads if r != "/dev/null"):
                    found = _run_script(one, given, "run", cwd, depth)
                    if found is not None:
                        return found
                continue
            if at is None:
                if fed and not stdin:
                    found = _refused("xargs's input")  # `xargs sh`: the file it runs is xargs's input
                    if found is not None:
                        return found
                continue
            operand, args, how = words[i + 1 + at], words[i + 2 + at :], "run"
        elif name in _MAKES:
            found = _makefile_escape(words[i + 1 :], cwd)
            if found is not None:
                return found
            continue
        elif "/" in word and re.search(r"\s", word) and any(_program(w) == "parallel" for w in words[:i]):
            # parallel runs a command string through the shell (`parallel --pipe 'xargs cp /tmp/x'`): the scripts
            # it runs are the string's own (what else it does is the wrapper checks', which read parallel's input)
            found = _script_escape(_tokens(_unshield(word)), cwd, depth + 1)
            if found is not None:
                return found
            continue
        elif "/" in word:
            operand, args, how = word, words[i + 1 :], "word"
        else:
            # xargs hands the script its input as words; `parallel --pipe` hands it the input on stdin instead
            piped = name == "parallel" and any(w in ("--pipe", "--pipepart", "--spreadstdin") for w in words[i + 1 :])
            fed = fed or (name in ("xargs", "parallel") and not piped)
            continue
        hands = _hands_kb(words[:i], args, reads or [], strings or [], cwd)
        if any(_ASSIGN.match(w) for w in words[:i]) or _STATE["exported"]:
            hands = (*hands, ENV_HANDED)  # the command sets the script's environment
        _STATE["prefix_names"] = [w.split("=", 1)[0] for w in words[:i] if _ASSIGN.match(w)]
        stdin_free = not (reads or strings) and not fed and pipe_in is None
        found = _run_script(
            operand, [*args, _FED] if fed else args, how, cwd, depth, hands_kb=hands, stdin_free=stdin_free
        )
        if found is not None:
            return found
    return None


# An option that hands a program its own program to run: a shell's `-c` (alone or in a cluster), an interpreter's
# `-e`, `--eval`, `--command`.
_PROGRAM_OPTION = re.compile(r"-[A-Za-z]*[ce]|--(?:eval|exec|execute|command)(?:=.*)?")


# git's subcommands that send the repository somewhere, for a command word built at run time in a tracked script.
_PUSHES = frozenset({"push", "send-email", "http-push", "send-pack"})


def _launches(word: str) -> bool:
    """Whether ``word`` names a program to run, as the run's PATH finds it (``sleep``, ``git``), or a builtin."""
    import shutil

    if not re.fullmatch(r"[A-Za-z0-9_][\w.+-]*", word):
        return False
    builtins = ("eval", "exec", "command", "builtin", "source", "time", "noglob", "nocorrect")
    return word in builtins or shutil.which(word, path=_STATE["run_path"] or os.defpath) is not None


def _shell_guess_escape(
    words: list[str], segment: str, strings: list[str], fed: str | None, cwd: str, depth: int
) -> str | None:
    """A program a run-written script builds at run time (`x=$(printf sh); $x …`), as the shell or interpreter it
    may be (review of #840, round 9): handed a program to run (`-c '…'`, `-e '…'`) it is denied, as a computed
    word the gate can't follow; the file its first operand names is judged as `sh FILE` would judge it; with no
    operand, what it is fed is judged as a shell's stdin (_shell_stdin_escape)."""
    at = words.index(_UNKNOWN_READER)
    args = [w for w in words[at + 1 :] if w != "--"]
    if any(_PROGRAM_OPTION.fullmatch(a) for a in args):
        return denied_word("handed_a_program")
    operands = [a for a in args if not a.startswith(("-", "+"))]
    if operands and _launches(operands[0]):
        # `x=$(printf nohup); $x sleep 9`: a program it runs, by name, says it may be nohup, setsid or xargs.
        return denied_word("launches_a_program")
    if operands:
        return _run_script(operands[0], operands[1:], "run", cwd, depth)
    if fed is not None or _HD_MARK.search(segment) or strings:
        return _shell_stdin_escape(segment, strings, fed, depth)
    return None


def _script_writes_escape() -> str | None:
    """After the walk: a script the command ran beside a writer the gate couldn't follow, or that it wrote after
    the gate read it. Either counts in any order: the walk's order isn't the shell's (a trap, zsh's TRAPEXIT, a
    `foreach`, `xargs`/`find -exec sh -c`, an `eval` run twice may run the script after the write; review of #840,
    round 2), and a write after the gate read the script can only matter by running before it."""
    runs: list[_Run] = _STATE["script_runs"]
    blind: list[_Blind] = _STATE["blind"]
    writes: list[_Write] = _STATE["writes"]
    for run in runs:

        def own(seq: int, run: _Run = run) -> bool:
            return run.seq < seq <= run.end  # its own text: what it does after it starts

        for b in blind:
            if own(b.seq) or (run.tracked and b.in_tracked):
                continue  # the vault's own tooling isn't taken to rewrite the vault's own scripts
            handed = any(
                run.path == t
                or (
                    os.path.dirname(run.path) == t.rstrip("/")
                    if b.shallow
                    else run.path.startswith(t.rstrip("/") + "/")
                )
                for t in b.targets
            )
            if b.seq > run.seq and not handed and (b.exact or not _STATE.get("repeats")):
                # After it, and not handed its path or a folder above it: it may write the script only before the
                # script runs again, which takes a loop, a trap or the like; a fetch writes only the paths it names.
                continue
            if run.vault and not handed:
                RECORDED_REWRITABLE.add(run.path)  # its bytes were the committed ones when judged; not handed over
                continue
            return f"{SCRIPT_FORM} (a program the gate can't follow may write it first)"
        for w in writes:
            if _covers(w, run.path) and not own(w.seq) and w.seq >= run.seq:
                return f"{SCRIPT_FORM} (written again after it runs)"
    return None


# perl's timeout idiom, as written: `perl -e 'alarm shift; exec @ARGV' N cmd …` is `timeout N cmd …`.
_PERL_TIMEOUT = re.compile(
    r"\s*alarm\s+shift(?:\s*\(\s*\)|\s+@ARGV)?\s*;\s*exec\s+@ARGV"
    r"(?:\s*(?:or|\|\|)\s*(?:exit\s*\d*|die\b[^;]*))?\s*;?\s*"  # `exec @ARGV or exit 127`: the vault's own
)


def _perl_timeout(words: list[str]) -> list[str]:
    """``words`` with perl's timeout idiom read as the launcher it is (``timeout N cmd …``): its operands are the
    command it runs, not files its program writes (review of #840, round 3; main judged a runner script passed to
    it as a protected write)."""
    for i in range(len(words) - 3):
        if re.fullmatch(r"perl[0-9.]*", _program(words[i])) and words[i + 1] == "-e":
            # Its seconds may be any word (`"${DRIVER_TIMEOUT:-300}"`): alarm reads it, nothing runs it.
            if _PERL_TIMEOUT.fullmatch(words[i + 2]) and not words[i + 3].startswith("-"):
                return [*words[:i], "timeout", *words[i + 3 :]]
    return words


def _env_words(value: str) -> list[str]:
    """The words of an `env -S` string (BSD env's `\\_` is a space, as _runner_targets reads it)."""
    return _tokens(value.replace("\\_", " "))


def _split_env_strings(words: list[str]) -> list[str]:
    """``words`` with `env -S STRING` (`--split-string`) spelled out: STRING is the words of the command env runs
    (`env -S 'sh x.sh'` runs `sh x.sh`; review of #840, round 2)."""
    for i, w in enumerate(words):
        if _program(w) != "env":
            continue
        j = i + 1
        while j < len(words):
            a = words[j]
            if (a == "--split-string" or re.fullmatch(r"-[i0v]*S", a)) and j + 1 < len(words):
                keep = [a[:-1]] if len(a) > 2 and not a.startswith("--") else []  # `-iS 'sh x'`: -i stays
                return [*words[:j], *keep, *_split_env_strings(_env_words(words[j + 1]) + words[j + 2 :])]
            if a.startswith("--split-string="):
                return [*words[:j], *_split_env_strings(_env_words(a.split("=", 1)[1]) + words[j + 1 :])]
            if re.fullmatch(r"-[i0v]*S.+", a):
                at = a.index("S")
                return [*words[:j], *[a[:at]] * (at > 1), *_split_env_strings(_env_words(a[at + 1 :]) + words[j + 1 :])]
            if a in ("-u", "--unset", "-C", "--chdir", "-P"):
                j += 2  # an option with its value
                continue
            if not a.startswith("-") and not _ASSIGN.match(a):
                break
            j += 1
    return words


def _segment_escape(
    words: list[str],
    literal_words: list[str],
    segment: str,
    targets: list[str],
    literal_reads: list[str],
    strings: list[str],
    fed: str | None,
    cwd: str,
    oldpwd: str | None,
    depth: int,
    next_op: str,
) -> str | None:
    """One segment's verdict, its command words filled in (see :func:`_command_word_variants`)."""
    if _STATE.get("late") or (_STATE.get("deadline") is not None and time.monotonic() > _STATE["deadline"]):
        return TOO_SLOW  # fail closed before the hook's timeout would allow the call
    if _UNKNOWN_READER in words:
        # A program built at run time: guessed at as each program it may be (_unknown_reader_escape), in a script's
        # text too, where each guess's verdict is then recorded or stands as the script's mode has it
        # (_segment_found): a hooks write, a changed HOME or one of git's critical forms stands everywhere (review
        # of #840, round 9). In a run-written script it may also be a shell (_shell_guess_escape).
        top = _top()
        found = _hook_write_form(words, targets, cwd, fed)
        if found is None and top is not None and top[2] == RUN_WRITTEN:
            found = _shell_guess_escape(words, segment, strings, fed, cwd, depth)
        if found is None:
            found = _unknown_reader_escape(
                words, literal_words, literal_reads, targets, cwd, oldpwd, removes=top is None or top[2] != OWN
            )
        if found is None and top is not None and top[2] != FULL and _GIT_READ is not None:
            # As git, in a tracked script: a push stands (`$x push origin main`). Only the subcommands that send
            # the vault out: any other first word (`config`, `-c`, `fetch`) is as likely another tool's.
            at = words.index(_UNKNOWN_READER)
            args = [_unshield(w) for w in words[at + 1 :]]
            i = 0  # past git's own leading options (`$x -C . push`, `$x --no-pager push`: review of #840, round 10)
            while i < len(args) and args[i].startswith("-"):
                i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path") else 1
            if args[i : i + 1] and args[i] in _PUSHES and _git_like_args(args):
                found = _git_allowlist_form(["git", *words[at + 1 :]])
        if found is None and top is not None and top[2] != FULL:
            # What it is can't be followed: recorded against the script (the event for the word's kind is the
            # gate's command_word callback's, as at the top level).
            found = _record(denied_word("computed"))
        return found
    found = _words_escape(words, depth)
    if found in (None, "detach"):
        # A protected write, or a command ssh runs (its ProxyCommand), says more than that it detaches: a caller
        # that runs it as a command (`rsync -e 'ssh …'`) lets "detach" by (B5 of #855's review).
        found = _hook_write_form(words, targets, cwd, fed) or _ssh_escape(words, cwd, depth) or found
    if found is None:
        found = _wrapped_escape(words, cwd, fed, depth)
    if found is None and _SCRIPT is not None and next_op != "(" and not _STATE.get("no_scripts"):
        found = _script_escape(words, cwd, depth, literal_reads, strings, fed)
    if found is None and next_op != "(":  # `f()` defines f
        for i in _command_word_indexes(words):
            if words[i] in _STATE["functions"]:
                found = _call_escape(words[i], words[i + 1 :], depth)
                if found is not None:
                    return found
    if found is None and _PROTECT is not None:
        for program in _interpreter_programs(words, segment, strings, fed) or []:
            found = _program_escape(program, cwd, depth)
            if found is not None:
                break
    if found is None and _shell_stdin_program(words):
        found = _shell_stdin_escape(segment, strings, fed, depth, _stdin_args(words))
    if found is None and (_SECRET is not None or _KB_READ is not None):
        found = _secret_read(literal_words, literal_reads, cwd)
        # What an interpreter reading its program from stdin gets (here-documents, here-strings, a pipe's text).
        stdin = _stdin_for_reads(segment, strings, fed, _STATE.get("command", segment)) if _KB_READ is not None else []
        if found is None and _KB_READ is not None:
            _STATE["depth_now"] = depth
            found = _kb_read(
                literal_words,
                literal_reads,
                cwd,
                fed,
                oldpwd,
                stdin,
                segment,
                targets,
                handed_stdin=bool(strings) or _HD_MARK.search(segment) is not None,
                programs=_stdin_programs(segment, strings, fed),
            )
        if found is None and _KB_READ is not None:
            found = _sender_stdin_read(literal_words, segment, strings, fed, cwd, oldpwd, depth)
        if found is None and _GIT_READ is not None and _KB_READ is not None:
            found = _git_read(literal_words, cwd, oldpwd)
        if found is None and _GIT_READ is not None and _KB_READ is not None:
            found = _git_run_form(words)
        if found is None and _GIT_READ is not None and _KB_READ is not None:
            found = _git_allowlist_form(literal_words) or _git_copy_form(literal_words)
        if found is None and _GIT_READ is not None and _KB_READ is not None:
            programs = _git_programs(words, cwd)
            if _EMBEDDED is not None:
                _EMBEDDED.extend(programs)
            else:  # no caller to judge them in full: at least what run_escape sees
                for program in programs:
                    found = _run_escape(program, depth + 1)
                    if found is not None:
                        break
        if found is None and _KB_READ is not None:
            for program in _other_programs(words, stdin):  # awk's system("…"), perl's backticks: commands too
                # It runs in this segment's folder: `cd action-items; awk 'BEGIN{system("cat context/x")}'`.
                inner = _run_escape(f"cd {shlex.quote(cwd)} && {program}" if cwd else program, depth + 1)
                if inner is not None and inner != "detach":
                    found = inner
                    break
    return found


def _wrapped_escape(words: list[str], cwd: str, fed: str | None, depth: int) -> str | None:
    """Each command a runner, ``find``, ``fd``, ``xargs`` or ``parallel`` runs (:func:`_run_commands`), judged in
    full as a command of its own, in the folder it runs in: ``env -C ~ sh -c '…'``, ``find … -exec awk
    'BEGIN{system(…)}' ';'``, ``timeout 5 rsync -e '…'``. The write judge alone sees only what the command itself
    writes (B2 of #855's review). The segment's own command, unwrapped and where it already runs, is the
    segment's verdict already."""
    i = 0
    while i < len(words) and (words[i] in _KEYWORDS or words[i] in _HEAD_WORDS or _ASSIGN_ANY.match(words[i])):
        i = _past_word(words, i)
    for command, _files, folder in _run_commands(words, cwd, fed):
        if not command or (folder == cwd and command == words[i:]):
            continue
        program = shlex.join(command)
        name = _program(command[0])
        script = _bound_script(command[1:], name) if name in _SHELLS else None
        if script is None and name == "eval":
            script = " ".join(command[1:])
        if script is not None and folder:
            program = script  # a nested shell's script starts in the folder it was given, not the walk's ""
        inner = _run_escape(f"cd {shlex.quote(folder)} && {program}" if folder else program, depth + 1)
        if inner is not None:
            return inner
    return None


def _ssh_escape(words: list[str], cwd: str, depth: int) -> str | None:
    """A command ``ssh`` or ``sftp`` runs on this machine (``-o ProxyCommand=…``, ``LocalCommand``,
    ``KnownHostsCommand``; sftp's ``-S`` and ``-D`` programs), judged as a command in the folder it runs in."""
    from scout.kb import raw_read
    from scout.kb.other_reads import ssh_commands

    stripped = raw_read._strip(words).words
    if not stripped:
        return None
    for program in ssh_commands(raw_read._command_name(stripped[0]), stripped[1:]):
        inner = _run_escape(f"cd {shlex.quote(cwd)} && {program}" if cwd else program, depth + 1)
        if inner not in (None, "detach"):
            return inner
    return None


def _stdin_args(words: list[str]) -> list[str]:
    """What a shell that runs its stdin gets as ``$0``, ``$1``…: its name, then the words after its options
    (``sh -s a b``), or none."""
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS or _program(words[0]) in _PREFIX):
        words = words[1:]
    if not words or _program(words[0]) not in _SHELLS:
        return []
    at = _stdin_args_at(words[1:], _program(words[0]))
    return [words[0], *words[1 + at :]] if at is not None and 1 + at < len(words) else []


def _shell_stdin_escape(
    segment: str, strings: list[str], fed: str | None, depth: int, args: list[str] | None = None
) -> str | None:
    """A shell that runs its stdin (``sh <<EOF``, ``… | bash``): judge those commands, with the arguments it is
    given (``sh -s a b``) as their ``$1``…. From a pipe, only what ``echo``/``printf``/``cat <<EOF`` feed it can be
    read; in a run anything else is unresolved."""
    programs = [*_segment_bodies(segment), *strings]
    if not programs and fed is not None:
        feeder = _tokens(_redirects(fed)[0])
        if feeder and _program(feeder[0]) in ("echo", "printf"):
            programs.append(" ".join(w for w in feeder[1:] if not w.startswith("-")))
            programs += _fed_texts(fed)  # as it prints it: zsh's echo reads `\x72` as `r`
        programs += _segment_bodies(fed)
        if not programs and _PROTECT is not None:
            from scout.kb.hook_paths import UNRESOLVED

            return UNRESOLVED
    return _merge([_run_escape(_bind_script(program, args or []), depth + 1) for program in programs])
