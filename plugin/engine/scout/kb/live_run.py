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

import fnmatch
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
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from scout.kb import shell_prefixes
from scout.kb.shell_syntax import REDIRECT_FD, REDIRECT_OPS, python_glob

if TYPE_CHECKING:
    from scout.kb.git_read import GitRead
    from scout.kb.other_reads import OtherReads
    from scout.kb.raw_read import _Stripped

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


# A runtime's markers: its argv words and, when it names one, the program argv[0] must be (ProcessMarkers).
Markers = tuple[tuple[str, ...], str | None]


def marker_sets() -> tuple[Markers, ...]:
    """Each registered agent runtime's run markers (spec 2026-11-13 §8.5, Liveness); Claude Code's always."""
    sets: list[Markers] = [(_CLAUDE_MARKERS, None)]
    try:
        from scout.agent_runtimes import registry

        for rid in registry.ids():
            m = registry.get(rid).process_markers()
            entry: Markers = (tuple(m.argv_words), m.program)
            if entry[0] and entry not in sets:
                sets.append(entry)
    except Exception:  # noqa: BLE001 - a broken adapter must not blind liveness to Claude runs
        pass
    return tuple(sets)


def _has_markers(command: str, words: tuple[str, ...], program: str | None) -> bool:
    """Whether ``command`` (``ps``'s, its argv joined by spaces) carries ``words``.

    Without a ``program``, each word anywhere in it (Claude's, Codex's and Gemini's sets, as before). With one,
    argv[0]'s basename is ``program`` and each word is a whole token after it. ``ps`` loses argv's quoting, so an
    absolute argv[0] may hold spaces: a prefix of tokens is taken for it only while no token starts a flag
    (``-``) or another path (``/``), and only when that spaced path is a file here. So an interpreter or a shell
    running ``…/agy`` as its argument is never the run's agy (review of #898)."""
    if program is None:
        return all(w in command for w in words)
    tokens = command.split(" ")
    for i, token in enumerate(tokens):
        if i and (not tokens[0].startswith("/") or token.startswith(("-", "/"))):
            return False
        argv0 = " ".join(tokens[: i + 1])
        if os.path.basename(argv0) == program and (i == 0 or os.path.isfile(argv0)):
            rest = set(tokens[i + 1 :])
            return all(w in rest for w in words)
    return False


def run_processes(vault: Path, table: Mapping[int, Proc], *, holder: int | None) -> set[int]:
    """The live processes of a scheduled run of ``vault`` (see the module doc)."""
    roots = _vault_paths(vault)
    # The wrapper at its v1 and v2 paths: during the layout move a woken v1 runner shows one, a v2 run the other.
    wrappers = {f"{r}/{d}/claude-with-retry.sh" for r in roots for d in ("scripts", "scout/scripts")}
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
        elif any(_has_markers(cmd, words, program) for words, program in markers) and any(r in cmd for r in roots):
            out.add(p.pid)
    return out


_ANY_RUNNER_RE = re.compile(r"(?:^|[\s/])run-[\w.-]+\.sh(?:\s|$)")


def queued_runners(vault: Path, table: Mapping[int, Proc], *, holder: int | None) -> set[int]:
    """Runner processes of ``vault`` other than the lock holder: queued on the lock, or a holder's children.

    The layout move needs none queued (spec 2026-11-26 §4.3 precondition 1): a runner waiting for the lock
    wakes with the paths it started with. Any ``run-*.sh`` counts, the vault's own runners too.
    """
    roots = _vault_paths(vault)
    out: set[int] = set()
    for p in table.values():
        if p.stat.startswith("Z") or p.pid == holder:
            continue
        if _ANY_RUNNER_RE.search(p.command) and any(r in p.command for r in roots):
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
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)(?:[ \t]|\\\n)*")  # its tag: _heredoc_tag
_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
_DETACH = {
    "nohup", "setsid", "disown", "launchctl", "osascript", "open", "tmux", "screen", "script", "at", "batch",
    "daemonize", "start-stop-daemon", "systemd-run", "ssh", "mosh",
}  # fmt: skip
# The words that run the next one as written (scout.kb.shell_prefixes.MODIFIERS: zsh's `noglob`, `nocorrect`,
# `-`, `builtin`, and sudo, nice, time, xargs; their Homebrew `g` names; busybox and toybox before an applet).
# env, nohup and the shells are judged here on their own.
_PREFIX = (
    set(shell_prefixes.MODIFIERS)
    | {gnu for gnu, name in shell_prefixes.GNU.items() if name in shell_prefixes.MODIFIERS}  # gnice, gxargs, gtime
    | shell_prefixes.MULTICALL  # `busybox sh -c …` runs sh
)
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


# Python's own long options (3.12 and up): those that take no value, and the one that takes one. Any other long
# option before ``-c``/``-m`` is one this parse doesn't know, so the launch is judged unknown (review of #976, round 3).
_PYTHON_LONG_FLAGS = {"--help", "--help-env", "--help-xoptions", "--help-all", "--version"}
_PYTHON_LONG_VALUED = "--check-hash-based-pycs"


def _python_launch(args: list[str]) -> tuple[str, str, list[str]] | None:
    """What ``python [options] -m MODULE ARGS``, ``-c CODE ARGS`` or ``- ARGS`` runs: ``("m", MODULE, ARGS)``,
    ``("c", CODE, ARGS)`` or ``("-", "", ARGS)`` (its program on stdin); ``("?", OPTION, ARGS)`` for a long option
    this parse doesn't know, before any of those (fail closed); None for a script or neither.

    Short options are read as Python reads them: ``-Pm scout``, ``-IPm scout``, ``-mscout``, ``-W ignore -m scout``.
    A letter that takes a value (``c``, ``m``, ``W``, ``X``) takes the rest of its cluster, else the next word. Long
    options: ``--check-hash-based-pycs never`` (or ``=never``) takes a value, :data:`_PYTHON_LONG_FLAGS` none.
    """
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-":
            return "-", "", args[i + 1 :]  # its program on stdin
        if a == "--" or not a.startswith("-"):
            return None  # a script, or the end of python's own options
        if a.startswith("--"):
            if a in _PYTHON_LONG_FLAGS or a.startswith(_PYTHON_LONG_VALUED + "="):
                i += 1
            elif a == _PYTHON_LONG_VALUED:
                i += 2
            else:
                return "?", a, args[i + 1 :]
            continue
        for at, letter in enumerate(a[1:], 1):
            if letter in "cmWX":
                value, used = (a[at + 1 :], 1) if at + 1 < len(a) else (args[i + 1] if i + 1 < len(args) else "", 2)
                if letter in "cm":
                    return letter, value, args[i + used :]
                i += used
                break
        else:
            i += 1
    return None


def _python_module(args: list[str]) -> tuple[str, list[str]] | None:
    """The module ``python [options] -m MODULE ARGS`` runs, and its arguments; None when it runs no module
    (:func:`_python_launch`)."""
    launch = _python_launch(args)
    return (launch[1], launch[2]) if launch is not None and launch[0] == "m" else None


# A Python program that may start Scout's engine: it names `scout` where a module name can stand (`import sys,
# scout.cli`, `"scout.cli"`, `'scout'`), not inside a path or word (`.scout-cache/`, `scout-plugin`, `/scout/`: a
# dreaming run's `python3 - <<EOF` helper reading `.scout-cache/` is no launcher, replay of #976 round 2), or it runs
# code it builds or loads at run time (exec, eval, compile, __import__, importlib, runpy, pkgutil), which can name
# it in pieces (`import_module('sc'+'out.cli')`). Its argv may be scoutctl's (review of #976, round 2).
_MAY_RUN_SCOUT = re.compile(
    r"(?<![\w.\-/~])scout(?![\w\-])|(?<![\w.])(?:exec|eval|compile|__import__|getattr)\s*\("
    r"|\b(?:importlib|import_module|runpy|run_path|run_module|pkgutil|resolve_name|builtins)\b|__builtins__"
)


def _may_run_scout(code: str) -> bool:
    """Whether a ``python -c`` or stdin program may start Scout's engine (:data:`_MAY_RUN_SCOUT`): one the gate
    can't read whole (a variable it can't fill in, a program piped from a command) counts."""
    from scout.kb.program_reads import PIPED

    return _MAY_RUN_SCOUT.search(code) is not None or "$" in code or PIPED in code


def _scoutctl_args(name: str, args: list[str]) -> list[str] | None:
    """The arguments a command gives scoutctl, by any path to scoutctl, as ``python -m`` any of Scout's modules
    (``scout``, ``scout.cli``, ``scout.__main__``: what :mod:`scout.kb.program_reads` trusts as Scout's own, review
    of #976), or as any ``python -c`` or ``python -`` program: one may load a helper that starts Scout's engine
    (``sys.path.insert(0, 'tmp'); import h``, a ``sitecustomize`` on ``PYTHONPATH``, a link to Scout's package under
    another name), which its text doesn't show (review of #976, round 3); else None."""
    if name == "scoutctl":
        return args
    if not name.startswith("python"):
        return None
    launch = _python_launch(args)
    if launch is None:
        return None
    kind, value, rest = launch
    if kind == "m":
        return rest if value.split(".")[0] == "scout" else None
    return rest if kind in ("c", "-") else None  # "?": python refuses the option, and _kb_read denies it


def _unquoted_code(code: str) -> str:
    """A ``-c`` program as the word the shell hands over spells it, its outer quotes gone."""
    if len(code) >= 2 and code[0] == code[-1] and code[0] in "'\"":
        return code[1:-1]
    return code


_LITERAL = re.compile(r"""(['"])((?:\\.|(?!\1).)*?)\1""")


def _joined_literals(code: str) -> list[str]:
    """A program's string literals, those written side by side or joined with ``+`` as one (``'knowledge-' +
    'base/x.md'``)."""
    out: list[str] = []
    current: str | None = None
    last = 0
    for m in _LITERAL.finditer(code):
        if current is not None and re.fullmatch(r"\s*(?:\+\s*)?", code[last : m.start()]):
            current += m[2]
        else:
            if current:
                out.append(current)
            current = m[2]
        last = m.end()
    if current:
        out.append(current)
    return out


# A string literal that may be a file's name: a path, or a note's or data file's name (`'people/p.md'`). Other
# literals (`d.get('scout')`, `r'x$'`) aren't judged: in a run whose cwd is inside the KB every word would resolve
# there (review of #976, round 3).
_PATH_LIKE = re.compile(r"/|\.(?:md|txt|json|ya?ml)$", re.IGNORECASE)


def _argv_files(rest: list[str]) -> list[str]:
    """The words of a program's argv judged as files: every word, and the value of an ``--option=value``; an
    option word on its own isn't a file's name."""
    out: list[str] = []
    for word in rest:
        if not word.startswith("-"):
            out.append(word)
        elif word.startswith("--") and "=" in word:
            out.append(word.split("=", 1)[1])
    return out


def _python_scout_reads(name: str, args: list[str], stdin: list[str]) -> list[str] | None:
    """What a ``python -c`` or ``python -`` program may hand Scout's engine as a file.

    Any such program: the value after a ``--file`` literal in its text (``sys.argv=[…, '--file', 'p.md']``), as a
    helper it loads may start Scout (``sys.path.insert(0, 'tmp'); import h``, a ``sitecustomize``) where its text
    doesn't show it (review of #976, round 4); _kb_read judges the ``--file`` options of its argv the same way
    (:func:`_scoutctl_args`). Its other operands keep the generic rules: a KB note handed to it is recorded, and an
    edit of one is a recorded edit.

    One whose text may start Scout itself (:func:`_may_run_scout`), besides: every word of its argv (``… main()" lab
    standing set t --file knowledge-base/x.md``, or a note it reads into an argv it builds from ``sys.argv[1]``; the
    value of an ``--option=value`` too), and every string literal of it that may be a file's name (:data:`_PATH_LIKE`).

    ``stdin``: the program a ``python -`` reads (here-documents, a pipe's text). None for any other command, and when
    there is nothing to judge."""
    if not name.startswith("python"):
        return None
    launch = _python_launch(args)
    if launch is None or launch[0] not in ("c", "-"):
        return None  # a script, a module (_scoutctl_args reads Scout's own), or an unknown option (_kb_read denies)
    kind, value, rest = launch
    if kind == "c":
        codes = [_unquoted_code(v) for v in _substitute(value)]  # `C='…'; python3 -c "$C"`
    else:
        from scout.kb.program_reads import PIPED

        codes = stdin or [PIPED]  # `python3 - … <<EOF`; nothing the gate can see is a program it can't read
    from scout.kb.other_reads import scoutctl_reads

    literals = [lit for code in codes for lit in _joined_literals(code)]
    # An argv it builds for a helper that starts Scout (`import h; sys.argv=[…, '--file', 'p.md']; h.main()`): the
    # value after a `--file` literal is judged whatever the text says, as the --file options of its argv are.
    paths = [lit for lit in scoutctl_reads(literals) if lit != "-"]
    if not any(_may_run_scout(code) for code in codes):
        return [_shield_single(lit) for lit in paths] or None
    paths += [lit for lit in literals if _PATH_LIKE.search(lit)]
    return [*_argv_files(rest), *(_shield_single(lit) for lit in paths)]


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


# The owner's question verbs: a run never answers, decides, dismisses, snoozes or reopens a question for the owner.
# `list` and `done` stay open to runs. The engine refuses each in a scheduled run too
# (scout.questions.cli._refuse_in_a_run); this denies it by name whatever the run did to its environment.
QUESTIONS_OWNER_FORM = "scoutctl questions owner verb"
_QUESTIONS_OWNER_VERBS = {"answer", "decide", "dismiss", "snooze", "reopen"}


def _questions_owner_verb(name: str, args: list[str]) -> bool:
    """``scoutctl questions answer|decide|dismiss|snooze|reopen``, by any path to scoutctl or as ``python -m
    scout``. ``--vault`` and its value are skipped, and so is the value of ``--text`` or ``--until`` (an answer that
    reads ``list`` is still an answer)."""
    rest = _scoutctl_args(name, args)
    if rest is None:
        return False
    words: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i] in ("--vault", "--text", "--until"):
            i += 2
            continue
        if not rest[i].startswith("-"):
            words.append(rest[i])
        i += 1
    return len(words) >= 2 and words[0] == "questions" and words[1] in _QUESTIONS_OWNER_VERBS


# The owner's step for an engine branch a run staged (#837): only the owner sends it to Scout's public repository.
ENGINE_OWNER_FORM = "scoutctl engine promote"
_ENGINE_OWNER = {"promote", "discard", "list", "inspect"}


def _scoutctl_words(name: str, args: list[str]) -> list[str] | None:
    """A scoutctl call's words (no options), launched as :func:`_scoutctl_args` reads it; else None. Other launchers
    (a script file, a copied scoutctl) are left to the write sandbox and the commands' own owner check."""
    rest = _scoutctl_args(name, args)
    return None if rest is None else [a for a in rest if not a.startswith("-")]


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

_WRITERS = {"tee", "rm", "unlink", "mv", "chmod", "chown", "chflags", "touch", "truncate", "rmdir", "shred", "trash"}
_COPIERS = {"cp", "install", "ln", "rsync"}  # the last argument is the one written
# A path at or below a .git folder, in any letter case.
_IN_GIT_DIR = re.compile(r"(?:^|/)\.git(?:/|$)", re.IGNORECASE)
# GNU coreutils as Homebrew names them (gcp, gmv, grm, gsed…): judged as the program they are. A copy or extract
# program's own spellings are scout.kb.other_reads.COPY_PROGRAMS' rows.
_GNU_NAMES = {
    **{f"g{name}": name for name in (*_WRITERS, "cp", "install", "ln", "dd", "sed", "find")},
    **shell_prefixes.GNU,  # genv, gnice, gnohup, gtimeout, gstdbuf, gxargs, gtime: the one shared table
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
# A sqlite3 command with something in it the gate can't check (scout.kb.other_reads.sqlite_call: a dot command that
# runs a program or reads a script, a file function whose path SQL builds, `-init`, a `<` script, SQL another
# command pipes in): a form of its own, so the run is told why (#911 review, round 3).
SQLITE_UNCHECKED = "a sqlite3 command the gate can't check"
# The characters the gate marks quoted text with (_SHIELD, UNSHIELD): one written in a command would read as a quote
# mark that isn't there (`select 1 as \ue002, readfile(…)` hid the call in a bracketed name: #911 review, round 7).
SHIELD_CHARS = "a character the gate keeps for itself (U+E000 to U+E006)"
# A here-document whose end the gate can't find (_unended_heredoc): #911 review, round 8.
HEREDOC_UNENDED = "a here-document the gate can't find the end of"
_SHIELD_CHARS = re.compile("[\ue000-\ue006]")
# A value that may hold code, expanded into the text eval or a nested shell's -c parses (found in a review of #1017,
# 2026-12-11): the outer shell expands `$v` in `eval "echo $v"` first, so `v='$(cat <KB glob>)'` runs a `cat` the gate
# read as quoted data. See :func:`_eval_text_sink`.
EVAL_TEXT_FORM = "a value expanded into code the shell parses again"
SCRIPT_PLAIN = "script_plain"  # the same, for a run that isn't bare (_bare_run): never trusted
# An operand handed to a script that isn't Scout's own: a KB note there is recorded (the gate: script_kb_operand),
# not denied, unless DENY_UNRESOLVED_READS or DENY_INTERPRETER_KB_EDITS is on. What the script does with it isn't in
# the command.
SCRIPT_OPERAND = "script_operand"
# What a copy that lands in the KB reads, and a note handed to one of the vault's own scripts: no KB read (the notes
# stay in the KB), but an agent's note the owner hasn't accepted would be one under another name.
KB_SOURCE = "kb_source"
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
# An operand of a program no read model covers (raw_read.unmodelled_program): it may read it, so the gate denies
# one that is a path in the KB that is there (a folder or a note); a path it can't work out is left alone.
UNMODELLED = "unmodelled"
# How _judge_read asks about a relative read from a folder the gate can't place (`x=$(pwd); cd "$x/knowledge-base"`,
# `cd ~-`, `pushd +1`): that folder may be any, so the read is the KB's when a KB path ends with what it names past
# the last part the gate can't work out (`knowledge-base/projects/n.md`, `n.md`, `p*/n.md`). Its word is the reader's
# kind ("file", "folder" or "covers"), NUL, that tail; the gate answers KB_READ or None (kb_read_gate._kb_tail_read).
KB_TAIL = "kb_tail"
# Where the system's own programs are: a command word in one of them is that program, judged by its name.
_SYSTEM_BIN = re.compile(r"^/(?:usr/(?:local/)?)?s?bin/[^/]+$|^/opt/homebrew/s?bin/[^/]+$|^/usr/libexec/[^/]+$")


# What the shell fills in inside a word (shielded: its quotes gone, a single-quoted `$` marked): `$NAME`, `${NAME}`,
# and anything else (`${x:-…}`, `$1`, `$@`), whose value the gate can't vouch for. A command substitution in a word
# is SUBST by now (`$__scout_subst__`, a variable no command sets), so a backtick left in one is literal; in an
# expanding here-document's body it is live (_TICK).
_EXPANSION = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*)|[{(0-9@*#?!$-])")
_TICK = re.compile(r"`")
# `${v:-word}`, `${v-word}`: filled when v is (_fill), with a word of plain characters only.
_DEFAULTED = re.compile(r"\$\{([A-Za-z_]\w*)(:?)-([A-Za-z0-9_./-]*)\}")
# A value the gate puts into a program as it is (_program_fillings): no quote, bracket, operator or space
# (`docs/a.md`, `2026-12-11`). Code made of it is still code, so the read models judge the program it makes.
_SAFE_VALUE = re.compile(r"[A-Za-z0-9_./-]*")
# The environment's own names a program may print (`print('$USER')`): put in from the hook's environment when the
# command doesn't set them (and their value is a _SAFE_VALUE). $PWD and $HOME come from the gate's own reading.
_ENVIRONMENT_NAMES = ("USER", "LOGNAME", "TMPDIR", "SHELL")
# awk's options that take a value: the program is the first word after them (unless -f gives it in a file).
_AWK_VALUES = {"-F", "-v", "-f", "--field-separator", "--assign", "--file", "-e", "--source", "-i", "--include"}
# What lets a command set a variable the gate can't follow (review of #1027, round 2): `source`/`.` of a file,
# `eval`, `trap`, `unset`, a nameref, or a builtin handed the name it sets in an expansion (`read "$n"`,
# `printf -v "$n"`, `export "$n=…"`). Any of them anywhere, and no variable is put in (_plain_only).
_OPAQUE_SETS = re.compile(
    r"(?<![\w$.-])(?:source|eval|trap|unset)(?![\w.-])"
    r"|(?:^|[;&|({\n]|\b(?:then|do|else|elif|if|while|until)\b)\s*\.\s"
    r"|\b(?:declare|typeset|local)\b[^;&|\n]*\s[-+][A-Za-z]*n"
    r"|\b(?:read|mapfile|readarray|getopts|vared|select|zparseopts|zstyle|strftime)\b[^;&|\n]*\s[\"']?\$"
    r"|\b(?:printf|print)\s+(?:-\S+\s+)*-[A-Za-z]*v\s*[\"']?\$"
    r"|\bset\s+[-+]A\s*[\"']?\$"
    r"|\b(?:declare|typeset|local|export|readonly|integer|float)\b[^;&|\n]*\s[\"']?\$\{?[A-Za-z_]\w*\}?[\"']?="
)
# A name's place in the command: read (`$v`, `${v}`, `${#v}`), or set as `v=` at a word's start.
_READ_BEFORE = re.compile(r"\$\{?[#!]?$")
_WORD_START = re.compile(r"(?:^|[\s;&|(){}`])$")
_FOR_BEFORE = re.compile(r"\bfor\s+$")


def _quoted_contents(text: str) -> list[tuple[int, int, str]]:
    """Each quoted span of ``text`` (single, double or `$'…'`): where its content starts and ends, and the content."""
    spans: list[tuple[int, int, str]] = []
    i, quote, start = 0, "", 0
    while i < len(text):
        c = text[i]
        if quote == "'":
            if c == "'":
                spans.append((start, i, text[start:i]))
                quote = ""
        elif c == "\\":
            i += 2
            continue
        elif quote == '"':
            if c == '"':
                spans.append((start, i, text[start:i]))
                quote = ""
        elif c in "'\"":
            quote, start = c, i + 1
        i += 1
    return spans


def _plain_only(name: str) -> bool:
    """Whether the command sets ``name`` only as the gate follows it: at most once, as a plain ``name=word`` or a
    ``for name in`` loop, and nowhere else names it but in ``$name``/``${name}`` (review of #1027, round 2: `v+=`,
    `v[0]=`, `${v:=…}`, `read v`, `getopts o v`, `exec {v}>`, `print -v v`, `set -A v`, `let`, `((v=…))` and the
    rest each set it in a way the gate doesn't follow). Text a program is handed is no shell word: a name inside a
    quoted span of more than itself (`-c "v = 1"`) or an here-document's body doesn't count, but a quoted name
    alone does (`read "v"`). Anything in _OPAQUE_SETS, and no name is plain."""
    cache: dict[str, bool] = _STATE["plain_only"]
    if name in cache:
        return cache[name]
    text = _STATE["command"]
    for body, _expands in _STATE["bodies"]:
        if body:
            text = text.replace(body, "\n")
    # `${v:=…}`, `"${v:=…}"`, `${v[0]:=…}`, zsh's `${v::=…}`: sets it, quoted or not (review of #1027, round 3).
    assigns = re.compile(rf"\$\{{{re.escape(name)}(?:\[[^\]]*\])?:{{0,2}}=")
    ok = _OPAQUE_SETS.search(text) is None and assigns.search(_STATE["command"]) is None
    if ok:
        prose = [(a, b) for a, b, content in _quoted_contents(text) if content.strip() != name]
        sets = 0
        for m in re.finditer(rf"(?<![\w]){re.escape(name)}(?!\w)", text):
            if any(a <= m.start() < b for a, b in prose):
                continue
            before, after = text[: m.start()], text[m.end() : m.end() + 3]
            if _READ_BEFORE.search(before):
                if before.endswith("{") and re.match(r":{0,2}=", after):
                    ok = False  # `${v:=x}` sets it
                    break
                continue
            if (re.match(r"=(?!=)", after) and _WORD_START.search(before)) or (
                _FOR_BEFORE.search(before) and re.match(r"\s+in\b", text[m.end() : m.end() + 4])
            ):
                sets += 1
                continue
            ok = False
            break
        ok = ok and sets <= 1
    cache[name] = ok
    return ok


# What moves the shell to a folder the gate doesn't follow, or makes $PWD the physical path (review of #1027, round
# 3): `builtin cd`, `command cd`, pushd/popd, `cd -P`, `set -P`, `set -o physical`, zsh's chase options, CDPATH, an
# alias, and a `cd` in a command that defines a function (its body's `cd` runs where it is called).
_PWD_UNFOLLOWED = re.compile(
    r"\b(?:builtin|command)\s+(?:-\S+\s+)*(?:cd|pushd|popd|chdir)\b|\b(?:pushd|popd|chdir|alias)\b"
    r"|\bcd\s+(?:-\S*\s+)*-[A-Za-z]*P|\bset\s+(?:[-+]\S+\s+)*-[A-Za-z]*P\b|\bset\s+[-+]o\s+physical"
    r"|\b(?:setopt|unsetopt)\b[^;&|\n]*(?:chase|cdable|auto_?cd)|\bcdable_?vars\b|CDPATH",
    re.IGNORECASE,
)
# $PWD itself, the one expansion _pwd_value allows in a command it fills $PWD into.
_PWD_EXPANSION = re.compile(r"\$(?:\{PWD\}|PWD(?!\w))")
_DEFINES_FUNCTION = re.compile(r"\bfunction\s+[\w.:-]+|[\w.:-]+\s*\(\s*\)\s*[{(]")


def _pwd_value(cwd: str) -> str | None:
    """``$PWD`` where the command runs (``cwd`` as run_escape keeps it: "" is the session's), or None when the gate
    can't tell: a `cd` to a path it can't work out, one it doesn't follow (_PWD_UNFOLLOWED, or a `cd` beside a
    function definition), a folder whose real path isn't a _SAFE_VALUE (a link to one named with code), or a
    command with any other `$` or backquote in it. A word the shell builds may be a `cd` anywhere a command starts
    (`c=cd; time -p $c dir`, `>/dev/null $c dir`, `repeat 1 $c dir`, `if $c dir`…), so the gate doesn't look for
    the places (review of #1027, round 6): no scheduled run's command in the replay corpus names $PWD at all."""
    if "$" in cwd or "`" in cwd or any(m in cwd for m in (MATCH, MATCH_FOLDER, MATCH_NAME, UNPLACED_CWD)):
        return None
    text = _STATE["command"]
    if (
        _PWD_UNFOLLOWED.search(text)
        or re.search(r"[$`]", _PWD_EXPANSION.sub("", text))
        or (_DEFINES_FUNCTION.search(text) and re.search(r"\bcd\b", text))
    ):
        return None
    session = _STATE.get("session_cwd")
    if cwd.startswith("/"):
        folder = cwd
    elif cwd.startswith("~"):
        home = _STATE.get("home") or os.environ.get("HOME")
        if not home or not re.match(r"~(?:/|$)", cwd):
            return None
        folder = home + cwd[1:]
    elif session:
        folder = posixpath.join(session, cwd)
    else:
        return None
    folder = posixpath.normpath(folder)
    return folder if _SAFE_VALUE.fullmatch(os.path.realpath(folder)) else None


def _fill_values(name: str, cwd: str) -> list[str] | None:
    """The values the gate puts in for ``$name`` in a program the shell builds (_program_fillings): the command's
    own, when it sets them plainly (_plain_only) and each is a _SAFE_VALUE; else $PWD, $HOME and the environment's
    own names (_ENVIRONMENT_NAMES) as the run has them. None: the gate can't vouch for it, so the program is denied
    (_built_program)."""
    if not _plain_only(name):
        return None
    values: list[str] | None = _STATE["vars"].get(name)
    if values is None:
        value: str | None = None
        if re.search(rf"(?<![\w$]){re.escape(name)}=", _STATE["command"]):
            # Handed down by the command (`USER=… bash -c …`, `env PWD=… sh -c`, `export TMPDIR=…`): a nested
            # shell's program gets that value, not the hook's (review of #1027, round 4).
            return None
        if name == "PWD":
            value = _pwd_value(_STATE.get("fill_cwd", ""))
        elif name == "HOME":
            value = _STATE.get("home") or os.environ.get("HOME")
        elif name in _ENVIRONMENT_NAMES:
            value = os.environ.get(name)
        values = None if value is None else [value]
    if not values or not all(_SAFE_VALUE.fullmatch(v) for v in values):
        return None
    return values


def _escaped(text: str, at: int) -> bool:
    """Whether the character at ``at`` follows an odd run of backslashes (`"\\$x"`: a `$` the program gets)."""
    return (at - len(text[:at].rstrip("\\"))) % 2 == 1


def _fill(text: str, values: dict[str, str]) -> str:
    """``text`` (shielded, or a here-document's body) with each live ``$NAME``/``${NAME}`` of ``values`` put in."""
    if not values:
        return text

    def one(m: re.Match[str]) -> str:
        name = m[1] or m[2]
        if name not in values or _escaped(text, m.start()):
            return m[0]
        return values[name]

    def defaulted(m: re.Match[str]) -> str:
        if m[1] not in values or _escaped(text, m.start()):
            return m[0]
        value = values[m[1]]
        return m[3] if m[2] and not value else value

    text = _DEFAULTED.sub(defaulted, text)
    return re.sub(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))", one, text)


def _unsafe_expansion(text: str, *, body: bool = False) -> bool:
    """Whether ``text`` (a shielded word, or an expanding here-document's body) still holds an expansion the shell
    fills in, one no backslash escapes: what the gate could put in, _program_fillings has put in by now."""
    found = [*_EXPANSION.finditer(text), *(_TICK.finditer(text) if body else ())]
    return any(not _escaped(text, m.start()) for m in found)


def _program_words(
    name: str, args: list[str], segment: str, fed: str | None = None
) -> tuple[list[str], list[str]] | None:
    """An interpreter's (python, perl, ruby, node, php, lua, R, awk…) program as the command gives it: its program
    words (``-c``/``-e`` values, awk's program), and, when it reads its program from stdin, the texts that may be
    it that the shell expands: here-documents (``python3 - <<EOF``), here-strings (``python3 <<< "…"``, shielded),
    and what is piped into it (``echo "…" | python3``: the feeding segment, shielded, and its here-documents).
    None for another program."""
    from scout.kb import raw_read
    from scout.kb.program_reads import INTERPRETER

    program = raw_read.program_name(name)
    if re.fullmatch(r"g?awk|mawk|nawk", program):
        i = 0
        while i < len(args):
            a = _unshield(args[i])
            if a == "--":
                i += 1
                break
            if a in ("-f", "--file") or a.startswith(("-f", "--file=")) and a not in ("-f",):
                return [], []  # its program is in a file
            if a in _AWK_VALUES:
                i += 2
                continue
            if not a.startswith("-") or a == "-":
                break
            i += 1
        return args[i : i + 1], []
    if not (INTERPRETER.fullmatch(program) or re.fullmatch(r"perl[0-9.]*", program)):
        return None
    programs, stdin = _program_flags(program, args)
    if not stdin:
        return programs, []
    bodies: list[tuple[str, bool]] = _STATE["bodies"]
    places = [segment, *([fed] if fed is not None else [])]
    expanding = [
        bodies[int(m[1])][0]
        for place in places
        for m in _HD_MARK.finditer(place)
        if int(m[1]) < len(bodies) and bodies[int(m[1])][1]
    ]
    filled: list[str] | None = _STATE.get("filled_strings")
    texts = list(filled if filled is not None else _redirects(_shield_quoted(segment))[3])
    if fed is not None:
        texts.append(_shield_quoted(_HD_MARK.sub("", fed)))
    return programs, [*expanding, *texts]


def _built_program(name: str, args: list[str], segment: str, fed: str | None = None) -> bool:
    """Whether an interpreter runs a program the shell builds first: a program word, or a text it reads its program
    from (_program_words), with an expansion the gate couldn't put in (_unsafe_expansion). The value goes into the
    program as code: `v="');import os;os.system('cat note');('"; python3 -c "print('$v')"` runs `cat note`, which
    the gate never sees. Denied as BUILT_COMMAND. In single quotes the program gets `$v` as written."""
    found = _program_words(name, args, segment, fed)
    if found is None:
        return False
    words, texts = found
    return any(_unsafe_expansion(w) for w in words) or any(_unsafe_expansion(t, body=True) for t in texts)


# How many ways a program the shell builds is filled in (a `for` loop's values multiply): past it, none is, and an
# expansion left in the program denies it.
MAX_FILLINGS = 16


def _program_fillings(
    words: list[str], literal: list[str], segment: str, strings: list[str], fed: str | None, cwd: str
) -> list[tuple[list[str], list[str], list[str], list[str] | None, str | None, dict[int, str]]]:
    """An interpreter's segment once for each way the gate can fill in what the shell puts into its program
    (_fill_values): its program words (and their shielded twins), its here-strings (plain, and shielded for
    _program_words), the text piped into it and its here-documents' bodies (by index), so the read models judge the
    program that runs (`f=system; python3 -c "os.$f('cat …')"` is `os.system('cat …')`: review of #1027, round
    2). An expansion it can't fill in stays, and denies the program (_built_program). Any other segment, and every
    other word, is judged as it is."""
    from scout.kb import raw_read

    same: list[tuple[list[str], list[str], list[str], list[str] | None, str | None, dict[int, str]]] = [
        (words, literal, strings, None, fed, {})
    ]
    stripped = raw_read._strip(literal)
    if not stripped.words:
        return same
    name = raw_read._command_name(stripped.words[0])
    found_words = _program_words(name, stripped.words[1:], segment, fed)
    if found_words is None:
        return same
    program = set(found_words[0])
    bodies: list[tuple[str, bool]] = _STATE["bodies"]
    places = [segment, *([fed] if fed is not None else [])]
    marks = sorted(
        {int(m[1]) for place in places for m in _HD_MARK.finditer(place) if int(m[1]) < len(bodies)}
        - {i for i in range(len(bodies)) if not bodies[i][1]}
    )
    shielded_strings = list(_redirects(_shield_quoted(segment))[3])
    shielded_fed = _shield_quoted(fed) if fed is not None else None
    texts = [
        *(w for w in literal if w in program), *shielded_strings, *(bodies[i][0] for i in marks),
        *([shielded_fed] if shielded_fed is not None else []),
    ]  # fmt: skip
    names = list(
        dict.fromkeys(
            [m[1] or m[2] for t in texts for m in _EXPANSION.finditer(t) if m[1] or m[2]]
            + [m[1] for t in texts for m in _DEFAULTED.finditer(t)]
        )
    )
    _STATE["fill_cwd"] = cwd
    found = {n: v for n in names if (v := _fill_values(n, cwd)) is not None}
    if not found:
        return same
    combos: list[dict[str, str]] = [{}]
    for n, choices in found.items():
        combos = [{**c, n: v} for c in combos for v in dict.fromkeys(choices)]
        if len(combos) > MAX_FILLINGS:
            return same
    aligned = len(words) == len(literal)
    strings_aligned = len(strings) == len(shielded_strings) and all(
        _unshield(a) == b for a, b in zip(shielded_strings, strings, strict=True)
    )
    out: list[tuple[list[str], list[str], list[str], list[str] | None, str | None, dict[int, str]]] = []
    for values in combos:
        new_words, new_literal = list(words), list(literal)
        if aligned:
            for i, (w, lw) in enumerate(zip(words, literal, strict=True)):
                if lw not in program:
                    continue
                filled = _fill(lw, values)
                if filled != lw and _unshield(lw) == w:  # else both stay, and the expansion denies the program
                    new_words[i], new_literal[i] = _unshield(filled), filled
        filled_strings = [_fill(t, values) for t in shielded_strings] if strings_aligned else shielded_strings
        new_strings = [_unshield(t) for t in filled_strings] if strings_aligned else strings
        new_fed = _unshield(_fill(shielded_fed, values)) if shielded_fed is not None else None
        out.append((new_words, new_literal, new_strings, filled_strings, new_fed,
                    {i: _fill(bodies[i][0], values) for i in marks}))  # fmt: skip
    return out


# An option whose value is a program to run (`-c`, `-e`, `--eval`…), alone (or after at most two other letters:
# `-Bc`, `-lne`; not `-message`) or with its value glued on (`-c'…'`).
_CODE_FLAG = re.compile(r"-[A-Za-z]{0,2}[ceE]|--(?:eval|exec|execute|command|code|run|print)")
_CODE_GLUED = re.compile(r"-[ceE](.+)|--(?:eval|exec|execute|command|code|run|print)=(.*)", re.S)


# The KB as a program names it: in a path (next to a `/`) or as a string of its own (`"knowledge-base"`).
_KB_IN_CODE = re.compile(
    r"(?:knowledge[-_]base|action-items/context)/|/(?:knowledge[-_]base|action-items/context)\b"
    r"|(['\"`])(?:knowledge[-_]base|action-items/context)\1"
)


def _kb_code_handed(args: list[str], bodies: list[str]) -> bool:
    """Whether a program the gate can't name (unmodelled, or a binary run by its path) is handed a program that
    names the KB: the value of an option that takes code (`-c`, `-e`, `--eval`…), or a here-document when it reads
    its program from stdin (an operand `-`, or no operand at all). Such a program may be an interpreter under
    another name (`./mypython -c 'open(…)'`, `python3-config - <<X`), whose program the gate can't read: denied,
    as a program piped into one is (program_reads.PIPED). The KB counts as named in a path or a string of its own
    (_KB_IN_CODE: `open("knowledge-base/x.md")`, `make_archive(…, "knowledge-base")`); text that only mentions it
    (`-m 'fix knowledge-base'`, `-e NOTE_DIR=knowledge-base`) is no program. A KB path that is there is judged
    whatever the option (UNMODELLED)."""
    plain = [_unshield(w) for w in args]
    code: list[str] = []
    for i, word in enumerate(plain):
        if _CODE_FLAG.fullmatch(word) and i + 1 < len(plain):
            code.append(plain[i + 1])
        elif (glued := _CODE_GLUED.fullmatch(word)) is not None:
            code.append(glued[1] if glued[1] is not None else glued[2])
    operands = [w for w in plain if not w.startswith("-") or w == "-"]
    if "-" in operands or not operands:
        code += bodies
    return any(_KB_IN_CODE.search(t.casefold()) for t in code)


def _script_word(word: str, cwd: str) -> bool:
    """Whether a command word runs a script by its path (`./scripts/x.sh`, `/tmp/y.py`): a text file there, whose
    operands follow the script policy (SCRIPT_OPERAND), not UNMODELLED's. A binary reached by a path
    (`/Library/Developer/CommandLineTools/usr/bin/m4`), or one that isn't there (yet), is judged by its name."""
    plain = _unshield(word)
    if "/" not in plain or _SYSTEM_BIN.match(plain) is not None:
        return False
    text = _judge_read(word, cwd, SCRIPT_TEXT)
    return text is not None and text.startswith(_SCRIPT_TEXT_MARK)


# Where an operand of a program no read model covers may spell a path besides its whole word: after a `--opt=`,
# a `,` or a `:` (`-v $PWD/knowledge-base:/kb`, `--mount type=bind,source=./knowledge-base`), past a response
# file's `@` or a URL's `file://` (percent-decoded too), and a single-dash option's glued value (`-iFILE`).
_OPERAND_SPLIT = re.compile(r"[=,:]")
# Where a path inside text may end: a space, a quote, a bracket, an operator (`file('knowledge-base/x.md')`).
_PATH_END = re.compile(r"[\s'\"()<>;|&,\[\]{}\\]")
# Options whose value is a message for people, not something a program opens (`-m 'see knowledge-base docs'`):
# text with a space in it there names a path only in a path or a string of its own (_KB_IN_CODE). Any other
# option's text is judged word by word (`-o 'platform shell zip -qr o.zip knowledge-base'`: review of #1027, r3).
_MESSAGE_OPTIONS = frozenset({
    "-m", "--message", "-message", "--title", "-title", "--body", "--subject", "--grep", "--description",
    "--comment", "--note", "--notes", "--summary", "--text", "-subtitle", "--subtitle",
})  # fmt: skip


def _is_message(words: list[str], i: int) -> bool:
    """Whether ``words[i]`` is a message option's value: after one (`-m TEXT`) or glued to one (`--title=TEXT`)."""
    plain = _unshield(words[i])
    if plain.partition("=")[0] in _MESSAGE_OPTIONS and "=" in plain:
        return True
    return i > 0 and _unshield(words[i - 1]) in _MESSAGE_OPTIONS


# How many ends a path that starts at a KB name inside text is tried with (a note's name may have spaces in it).
MAX_PATH_ENDS = 32


def _spelled_pieces(word: str) -> list[str]:
    """The pieces of an operand that may each be a path (_OPERAND_SPLIT), their whitespace and a response
    file's `@` stripped, and a percent-encoded one decoded (`file:///…/knowledge%2Dbase/x.md`)."""
    from urllib.parse import unquote

    out: list[str] = []
    for piece in _OPERAND_SPLIT.split(word):
        bare = piece.strip().lstrip("@").strip()
        if not bare:
            continue
        out.append(bare)
        if "\\" in bare:
            out.append(re.sub(r"\\(.)", r"\1", bare))  # `knowledge-base/my\ note.md` (review of #1027, round 4)
        if "%" in bare and (decoded := unquote(_unshield(bare))) != _unshield(bare):
            out.append(decoded)
    return out


def _operand_spellings(word: str, *, message: bool = False) -> list[str]:
    """The paths an operand of a program no read model covers may name: the word (its surrounding whitespace
    stripped), its pieces (_spelled_pieces), a single-dash option's glued value, and, for a piece that names
    the KB, each path that starts there: at the piece's start, at the KB name or at a `/~$.` before it, ending
    at the piece's end or at a place a path may end (_PATH_END: `-o 'platform shell cat knowledge-base/x.md'`,
    `"select * from file('knowledge-base/x.md')"`, `NODE_OPTIONS='--require ./knowledge-base/x.md'`). Text
    with a space in it handed to a message option (``message``: _MESSAGE_OPTIONS) that names the KB in no path or
    string of its own (_KB_IN_CODE: `-m 'see knowledge-base docs'`) is a message: the word alone."""
    from scout.kb.program_reads import _KB_NAME

    plain = _unshield(word)
    whole = word.strip()
    out = [word, whole]
    spaced = re.search(r"\s", plain.strip()) is not None
    if spaced and message and _KB_IN_CODE.search(plain.casefold()) is None:
        return [w for w in dict.fromkeys(out) if w and not w.startswith("-")]
    glued = [whole[2:].strip()] if re.match(r"-[^-]", whole) and len(whole) > 2 else []
    pieces = [*_spelled_pieces(whole), *(p for g in glued for p in [g, *_spelled_pieces(g)])]
    out += glued + pieces
    for piece in pieces:
        folded = _unshield(piece).casefold()
        for m in _KB_NAME.finditer(folded):
            starts = [j for j in range(m.start() + 1) if j == 0 or j == m.start() or piece[j] in "/~$."]
            ends = [e.start() for e in _PATH_END.finditer(piece, m.end())][:MAX_PATH_ENDS] + [len(piece)]
            out += [piece[j:e] for j in starts for e in ends]
    return [w for w in dict.fromkeys(out) if w and not w.startswith("-")]


# A brace sequence too long to spell out (`{1..100000}`), as a glob that matches every word it makes: digits (and a
# sign), or one letter.
_SEQUENCE = re.compile(r"\{-?\d+\.\.-?\d+(?:\.\.-?\d+)?\}|\{[A-Za-z]\.\.[A-Za-z](?:\.\.-?\d+)?\}")


def _brace_superset(word: str) -> str:
    """``word`` with each brace sequence written as a glob that covers it, when spelling it out would make more
    words than the gate checks (raw_read.brace_expand)."""
    from scout.kb import raw_read

    if raw_read.brace_expand(word) is not None:
        return word
    return _SEQUENCE.sub(lambda m: "[-0-9]*" if m[0][1] in "-0123456789" else "[A-Za-z]", word)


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
    from scout.kb.other_reads import ENV_NAMES

    for name in raw_read._read_names(words[0], words[1:]):
        # an option variable holds the whole line, not one of its words: a value the gate can't read (#872)
        _set_var(name, [SUBST] if name in ENV_NAMES else values)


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


_WORD_END = " \t\n;&|()<>"


def heredoc_op(s: str, i: int) -> tuple[int, bool, str | None, bool] | None:
    """The here-document operator ``<<`` or ``<<-`` at ``s[i]`` and its word, as the shell reads them: where the
    word ends, whether tabs are stripped, the delimiter (None where the gate can't be sure of it), and whether any of
    the word is quoted (then the body doesn't expand). None when no word follows.

    The delimiter is the whole word with its quotes taken off, every piece joined, as bash and zsh read it
    (measured): ``E'O'F``, ``"E"OF``, ``E\\OF``, ``$'EOF'`` and ``EOF''`` are all ``EOF``, and ``E$X`` is itself.
    Reading only the first piece (``E``) found no end line, so the body's lines were read as commands and the
    command it feeds got none (#911 review, round 8, D1). The shells disagree on ``$"…"`` (bash drops the ``$``),
    and a backslash in ``$'…'``, a backquote or an unclosed quote is past what the gate reads: no delimiter."""
    n, j = len(s), i + 2
    strip = s.startswith("-", j)
    j += strip
    while j < n and s[j] in " \t":
        j += 1
    start, out, quoted, sure = j, [], False, True
    while j < n and s[j] not in _WORD_END:
        c = s[j]
        if c == "'" or s.startswith("$'", j) or c == '"' or s.startswith('$"', j):
            ansi, q = c == "$", s[j + 1] if c == "$" else c
            k = j + 1 + ansi
            while k < n and s[k] != q:
                k += 2 if s[k] == "\\" and (q == '"' or ansi) else 1
            if k >= n:
                return None
            inner = s[j + 1 + ansi : k]
            if q == '"':
                sure = sure and not ansi and "$" not in inner and "`" not in inner
                inner = re.sub(r'\\([\\"$`])', r"\1", inner).replace("\\\n", "")
            elif ansi and "\\" in inner:
                sure = False
            out.append(inner)
            quoted, j = True, k + 1
        elif c == "\\":
            out.append(s[j + 1 : j + 2].replace("\n", ""))
            quoted, j = True, j + 2
        else:
            sure = sure and c != "`"
            out.append(c)
            j += 1
    if j == start:
        return None
    sure = sure and "$$" not in s[start:j]  # `$$'…'`: the shells split its quotes differently (_quoted_spans)
    return j, strip, "".join(out) if sure else None, quoted


def _comment_at(s: str, i: int, starts: str = " \t\n;&|(") -> bool:
    """Whether the ``#`` at ``s[i]`` (outside quotes) starts a comment: it starts a word, at the start of ``s`` or
    after one of ``starts`` that no backslash escapes. ``echo \\ #x; cat …`` has no comment: the escaped blank is a
    word's first character, so ``#x;`` is text and ``cat`` runs (#911 review, round 8, B2). A ``\\<newline>`` is
    gone before words are read, so ``echo \\<NL>#x`` is ``echo #x``."""
    j = i
    while j >= 2 and s[j - 1] == "\n" and s[j - 2] == "\\" and _escaped(s, j - 1):
        j -= 2
    if j == 0:
        return True
    return s[j - 1] in starts and not _escaped(s, j - 1)


def _dollar_starts(s: str, i: int) -> bool:
    """Whether the ``$`` at ``s[i]`` starts an expansion: it isn't escaped, nor the second of a ``$$`` (the process
    id, after which ``{``, ``[`` and ``(`` are other text)."""
    k = i
    while k > 0 and s[k - 1] == "$":
        k -= 1
    run = i - k  # the `$` directly before this one
    if k < i and _escaped(s, k):
        run -= 1  # `\$$`: the first is text
    elif k == i and _escaped(s, i):
        return False
    return run % 2 == 0


def _matched(s: str, i: int, open_: str, close: str) -> int:
    """The index of the ``close`` that ends an ``open_`` opened just before ``i`` (nested ones counted), else
    ``len(s)``: what bash's parse_matched_pair reads for ``${…}``, ``$[…]`` and ``((…))``. Quotes, backslashes and
    the substitutions inside are skipped; a ``<<`` or ``#`` inside is text, no here-document or comment."""
    n, depth = len(s), 1
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
        elif c == "'":
            j = s.find("'", i + 1)
            i = n if j < 0 else j + 1
        elif c == '"':
            i = _close(s, i + 1, '"') + 1
        elif c == "`":
            i = _close(s, i + 1, "`") + 1
        elif c == "$" and (skip := _expansion_end(s, i)) is not None:
            i = skip
        elif c == "$" and s.startswith("$(", i) and _dollar_starts(s, i):
            i = _close(s, i + 2, ")") + 1
        elif c == open_:
            depth, i = depth + 1, i + 1
        elif c == close:
            depth -= 1
            if depth == 0:
                return i
            i += 1
        else:
            i += 1
    return n


def _arith_end(s: str, i: int) -> int | None:
    """Where ``((…))`` at ``s[i]`` ends (the index after its ``))``) when the shell reads it as arithmetic: the
    pair the second ``(`` opens closes right before another ``)``. Else None: ``((cat x) )`` and ``$((cat x) | wc)``
    are subshells, as bash and zsh read them."""
    k = _matched(s, i + 2, "(", ")")
    return k + 2 if k + 1 < len(s) and s[k + 1] == ")" else None


def _expansion_end(s: str, i: int) -> int | None:
    """Where an expansion that is no command starts at the ``$`` at ``s[i]`` ends (the index after it):
    ``$((…))``, ``$[…]`` or ``${…}``. Inside one, ``<<`` is a shift or text and ``#`` no comment (#911 review,
    round 8, B1: ``echo ${x-<<EOF}`` and ``(( x = 1<<EOF ))`` hid the lines below them as a body). None for any
    other ``$``, or one that never closes."""
    if not _dollar_starts(s, i):
        return None
    if s.startswith("$((", i):
        return _arith_end(s, i + 1)
    for opener, open_, close in (("$[", "[", "]"), ("${", "{", "}")):
        if s.startswith(opener, i):
            k = _matched(s, i + 2, open_, close)
            return k + 1 if k < len(s) else None
    return None


def _in_bracket_word(s: str, i: int) -> bool:
    """Whether ``s[i]`` sits after an unclosed ``[`` in its word: in ``a[1<<EOF]=1`` bash reads the subscript of an
    assignment as one word, no here-document, while in ``echo a[1<<EOF]`` it reads one. The gate can't tell them
    apart, so a ``<<`` there is refused (:func:`_unended_heredoc`)."""
    k = i
    while k > 0 and (s[k - 1] not in " \t\n;&|()<>" or _escaped(s, k - 1)):
        k -= 1
    word = s[k:i]
    return word.count("[") > word.count("]")


def _unended_heredoc(command: str) -> bool:
    """Whether a here-document in ``command`` has no delimiter line the gate can find, in either reading of
    ``$$'`` (or the two readings find different ones). The shell would read its body to the end of the input, but
    the gate would read those lines as commands and give the command it feeds no input, so it is refused (#911
    review, round 8). A marker left where a body was cut out already is not one."""
    if "<<" not in command:
        return False
    readings = [_heredocs(command, even_dollars_escape=False)]
    if "$" in command and "'" in command:
        readings.append(_heredocs(command, even_dollars_escape=True))
        if set(readings[0]) != set(readings[1]):
            return True
    for docs in readings:
        for at, _end, _expands, body, _body_end, _after in docs:
            op = heredoc_op(command, at)
            if body < 0 and not (op and op[2] and _HD_MARK.fullmatch(op[2])):
                return True
    return False


_TICK_DEPTH = 4  # backtick substitutions nested deeper than this are read blind (_nested_ticks)


def _tick_spans(text: str, depth: int = 0) -> list[tuple[int, int]]:
    """Where ``text``'s backtick substitutions sit: (the opening backtick, the closing one), as :func:`_close` ends
    one (the next backtick with no backslash before it). Found outside single quotes and comments; inside double
    quotes too. A ``#`` comment in one ends at its closing backtick, in bash, sh and zsh (#911 review, round 9,
    K2: ``echo `true #`; cat …`` runs cat)."""
    if "`" not in text:
        return []
    if depth > _TICK_DEPTH:  # nested past the cap (`"$(… "$(…)" …)"`): a comment ends at any backslash or backtick
        return [(-1, j) for j, ch in enumerate(text) if ch in "\\`"]
    spans: list[tuple[int, int]] = []
    i, n, in_dq = 0, len(text), False
    inside = 0  # the end of the `${…}`, `$[…]` or `$((…))` text[i] is in: a `#` there is no comment
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
        elif c == "`":
            close = _close(text, i + 1, "`")
            spans += [(i, close), *_nested_ticks(text, i, close, depth)]
            i = close + 1
        elif in_dq:
            # A `$(…)`, `${…}`, `$[…]` or `$((…))` in "…" holds its own quotes: `"$(echo "'")"` is one string, so its
            # inner `"` ends nothing (#911 review, round 10, R10-2: the `'` after it hid every backtick below).
            if c == "$" and (skip := _expansion_end(text, i)) is not None:
                spans += _blind_ticks(text, i, skip, depth)
                i = skip
            elif c == "$" and text.startswith("$(", i) and _dollar_starts(text, i):
                close = _close(text, i + 2, ")")
                spans += [(a + i + 2, b + i + 2) for a, b in _tick_spans(text[i + 2 : close], depth + 1)]
                i = close + 1
            else:
                in_dq = c != '"'
                i += 1
        elif c == "(" and i >= inside and (skip := _bare_arith(text, i)) is not None:
            spans += _blind_ticks(
                text, i, skip, depth
            )  # `(( 1 #'1 ))`: no comment or quote in arithmetic (round 10, R10-3)
            i = skip
        elif c == "'":
            j = text.find("'", i + 1)
            i = i + 1 if j < 0 else j + 1  # one never closed opens nothing: the backticks after it are still found
        elif c == '"':
            in_dq = True
            i += 1
        else:
            if c == "$" and i >= inside and (skip := _expansion_end(text, i)) is not None:
                inside = skip
            if c == "#" and i >= inside and _comment_at(text, i):
                j = text.find("\n", i)
                i = n if j < 0 else j
            else:
                i += 1
    return spans


def _nested_ticks(text: str, at: int, close: int, depth: int = 0) -> list[tuple[int, int]]:
    """The backtick substitutions nested in the one from ``text[at]`` to ``text[close]``: the shell reads its body
    with ``\\```, ``\\$`` and ``\\\\`` unescaped, so ``echo `echo \\`true #\\`; cat …``` has a comment that ends at the
    inner ``\\``` and runs cat (#911 review, round 10, R10-1). Each span is in ``text``'s indices; an inner one ends
    at the backslash that starts its closing ``\\```, and one never closed at ``close``. Past
    :data:`_TICK_DEPTH` levels it reads no further: a comment there ends at the next backslash,
    so the gate reads more of the command, never less."""
    if "\\`" not in text[at:close]:
        return []
    if depth >= _TICK_DEPTH:
        return [(at, j) for j in range(at + 1, close) if text[j] == "\\"]
    chars: list[str] = []
    where: list[int] = []  # where in `text` each unescaped character's escape starts
    k = at + 1
    while k < close:
        if text[k] == "\\" and k + 1 < close and text[k + 1] in "$`\\":
            chars.append(text[k + 1])
            where.append(k)
            k += 2
        else:
            chars.append(text[k])
            where.append(k)
            k += 1
    inner = _tick_spans("".join(chars), depth + 1)
    return [(where[a], where[b] if b < len(where) else close) for a, b in inner]


def _tick_body(body: str, *, dq: bool = False) -> str:
    """A backtick substitution's body as the shell runs it: ``\\\\``, ``\\```, ``\\$`` unescaped, and ``\\"`` too
    when the backticks are inside ``"…"`` (in bash, sh and zsh). Each other backslash stays."""
    if "\\" not in body:
        return body
    specials = '$`\\"' if dq else "$`\\"
    out: list[str] = []
    k, n = 0, len(body)
    while k < n:
        if body[k] == "\\" and k + 1 < n and body[k + 1] in specials:
            out.append(body[k + 1])
            k += 2
        else:
            out.append(body[k])
            k += 1
    return "".join(out)


def _blind_ticks(text: str, start: int, end: int, depth: int = 0) -> list[tuple[int, int]]:
    """The backtick substitutions between ``start`` and ``end``, found with no regard to quotes or ``#``: for
    arithmetic and ``${…}``, where shells disagree on what those are. A span found too many only ends a comment
    early, so the gate reads more of the command, never less."""
    spans: list[tuple[int, int]] = []
    i = start
    while i < end:
        if text[i] == "\\":
            i += 2
        elif text[i] == "`":
            close = _close(text, i + 1, "`")
            spans += [(i, close), *_nested_ticks(text, i, close, depth)]
            i = close + 1
        else:
            i += 1
    return spans


def _blind_arith_end(s: str, i: int) -> int | None:
    """Where ``((…))`` at ``s[i]`` ends with its quotes not read as quotes, as zsh reads ``(( 1 #'1 ))`` (``#'1`` is
    a character's code), else None."""
    depth, k, n = 1, i + 2, len(s)
    while k < n:
        if s[k] == "\\":
            k += 2
            continue
        depth += {"(": 1, ")": -1}.get(s[k], 0)
        if depth == 0:
            return k + 2 if k + 1 < n and s[k + 1] == ")" else None
        k += 1
    return None


def _bare_arith(s: str, i: int) -> int | None:
    """Where a bare ``((…))`` at ``s[i]`` (no ``$``, ``<`` or ``>`` before it) ends when a shell reads it as
    arithmetic, the furthest of :func:`_arith_end` and :func:`_blind_arith_end`, else None. A ``#`` in one is text,
    no comment: ``(( 1 #)); cat …`` only fails the arithmetic and runs cat (#911 review, round 10, R10-3)."""
    if not s.startswith("((", i) or (i > 0 and s[i - 1] in "$<>" and not _escaped(s, i - 1)):
        return None
    ends = [end for end in (_arith_end(s, i), _blind_arith_end(s, i)) if end is not None]
    return max(ends) if ends else None


def _arith_spans(command: str) -> list[tuple[int, int]]:
    """Where the bare ``((…))`` arithmetic of ``command`` sits, outside quotes (:func:`_bare_arith`)."""
    if "((" not in command:
        return []
    masked = _mask_quoted(command)
    out: list[tuple[int, int]] = []
    i = 0
    while (i := masked.find("((", i)) >= 0:
        if (end := _bare_arith(command, i)) is not None:
            out.append((i, end))
            i = end
        else:
            i += 1
    return out


def _comment_end(text: str, i: int, ticks: list[tuple[int, int]]) -> int:
    """Where a ``#`` comment that starts at ``i`` ends: its line's end, or the backtick that closes the backtick
    substitution it is in (:func:`_tick_spans`), whichever comes first."""
    end = text.find("\n", i)
    end = len(text) if end < 0 else end
    return min([end, *(close for a, close in ticks if a < i < close)])


_TAG_PART = re.compile(r"""'([^']*)'|"([^"\\$`]*)"|\\([^\n])|(\$(?!['"({])|[^\s;&|<>()'"\\$`])""")


def _heredoc_tag(s: str, i: int) -> tuple[int, str, bool] | None:
    """The word at ``i`` that names where a here-document ends: the index after it, the word without its quotes and
    whether it had none (the body expands). None where it can't be read: there is none, or it is built."""
    word, plain, at = "", True, i
    while m := _TAG_PART.match(s, at):
        word += m[m.lastindex or 0]
        plain = plain and m.lastindex == 4
        at = m.end()
    return None if at == i or s[at : at + 1] in tuple("'\"\\$`(") else (at, word, plain)


def _quoted_spans(text: str, *, even_dollars_escape: bool = False) -> list[tuple[int, int]]:
    """Where the quoted strings of ``text`` sit, as the shell reads them (each span includes its quotes).

    A backslash outside quotes escapes the next character, so ``\\'`` and ``\\"`` open nothing. Single
    quotes take no escapes; double quotes and ``$'…'`` do. A quote in a comment opens nothing (the
    comment's text is left as it is). A quote that is never closed is no span.

    Shells disagree on ``$$'``: bash reads the process id and then a plain single quote, zsh and sh read
    a ``$`` and then ``$'…'``. ``even_dollars_escape`` picks the second reading for an even run of ``$``.
    """
    return list(_quote_scan(text, even_dollars_escape, _STATE["bash"])[0])


@functools.lru_cache(maxsize=256)
def _quote_scan(text: str, even_dollars_escape: bool, bash: bool) -> tuple[list[tuple[int, int]], list[int]]:
    """:func:`_quoted_spans`, and where each comment starts: a ``#`` that starts a word outside quotes, except in a
    ``${…}`` or ``((…))``, where it is text (``${x/ #a/b}``, ``$(( #c ))``). Callers must not change the lists.
    ``bash``: as bash 3.2 reads it (:func:`_bash_close`), whose ``$(…)`` starts a comment only after a blank."""
    close = _bash_close if bash else _zsh_close
    spans: list[tuple[int, int]] = []
    comments: list[int] = []
    i, n = 0, len(text)
    dollars = 0  # how many unescaped "$" come directly before text[i]
    text_until = 0  # the end of the `${…}` or `((…))` text[i] is in
    failed = 0  # the `((` that were no arithmetic
    first = inside = 0  # bash's `$(…)` text[i] is in: its first index and its end
    ticks: list[tuple[int, int]] | None = None  # the backtick substitutions, once a comment needs them
    while i < n:
        c = text[i]
        if bash and i >= inside and text.startswith(("$(", "<(", ">("), i):
            first, inside = i + 2, _bash_close(text, i + 2, ")")[0]
        if i < inside:
            if c == "#" and (i == first or text[i - 1] in " \t\n"):
                if i == first or not _escaped(text, i - 1):  # else its own command reads no comment there
                    comments.append(i)
                i, dollars = _line_end(text, i), 0
                continue
        elif c == "#" and i >= text_until and _comment_may_start(text, i, " \t\n;&|("):
            comments.append(i)
            if ticks is None:
                ticks = _tick_spans(text)
            i, dollars = _comment_end(text, i, ticks), 0  # `echo `true #`; cat …` (#911 review, round 9, K2)
            continue
        if i >= text_until and c in "{[" and dollars:
            end = close(text, i + 1, "}" if c == "{" else "]")[0]
            text_until = end if end < n else text_until  # one never closed hides no comment; `$[1 #]` is arithmetic
        elif i >= text_until and text.startswith("((", i) and failed < _MAX_NO_ARITHMETIC:
            arithmetic = _bash_arithmetic(text, i) if bash else _zsh_arithmetic(text, i)
            text_until = arithmetic[0] if arithmetic else text_until
            failed += arithmetic is None
        if c not in "'\"":
            dollars = dollars + 1 if c == "$" else 0
            i += 2 if c == "\\" else 1
            continue
        escapes = dollars % 2 == 1 or (dollars > 0 and even_dollars_escape)
        dollars = 0
        j = close(text, i + 1, '"')[0] if c == '"' else i + 1  # `"${a:-"it's"}"` is one string
        while j < n and text[j] != c:
            j += 2 if escapes and text[j] == "\\" else 1
        if j < n:
            spans.append((i, j + 1))
            i = j + 1
        else:
            i += 1
    return spans, comments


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
    late: list[tuple[int, int]] = []
    docs = _heredocs(command, even_dollars_escape=False, late=late)
    if "$" in command and "'" in command:
        agreed = set(_heredocs(command, even_dollars_escape=True))
        docs = [doc if doc in agreed else (doc[0], doc[1], doc[2], -1, -1, -1) for doc in docs]
    edits = [(at, end, "") for at, end in late]
    bodies: list[tuple[str, bool]] = []
    for number, (at, end, expands, body, body_end, after) in enumerate(docs):
        edits.append((at, end, f"<<__scout_hd_{start + number}__"))
        bodies.append((heredoc_text(command, at, body, body_end) if body >= 0 else "", expands))
        if body >= 0:
            edits.append((body, after, ""))
    text, kept = "", 0
    for at, end, put in sorted(edits):
        if at < kept:  # in what a `$(…)` takes in
            kept = max(kept, end)
            continue
        text += command[kept:at] + put
        cut_off = _STATE["bash"] and end < len(command)  # by its `$(…)`'s end: a comment on its operator's line is over
        if not put and command[end - 1] != "\n" and text.endswith("\n") and not cut_off:
            text = text[:-1]  # the last line was the delimiter: its operator's line ends the text
        kept = end
    return text + command[kept:], bodies


def _heredocs(command: str, *, even_dollars_escape: bool, late: list[tuple[int, int]] | None = None) -> list[_HereDoc]:
    """The here-documents of ``command``, in the order of their operators.

    A ``<<`` in a comment or inside a quoted string (one that runs over several lines too) opens nothing. A
    body starts after the end of its operator's line, which a string spanning lines pushes down. A
    here-document inside ``$(…)`` or backticks is one all the same, but its body has to start inside them:
    when they close on the operator's own line the lines below are commands. Read a line at a time,
    `true # <<EOF` hid the commands below it as a body.

    ``late`` (as bash 3.2 reads it) gets what each ``$(…)`` takes in past the ``)`` that ends it once its bodies are
    cut out: bash counts a body's quotes and parentheses when it looks for the end, then runs none of that.
    """
    ops: list[tuple[int, int, bool]] = []
    cuts: dict[int, tuple[int, int, int]] = {}
    failed = 0  # the `((` that were no arithmetic

    def arithmetic_end(i: int) -> int:
        nonlocal failed
        found = _arithmetic(command, i) if failed < _MAX_NO_ARITHMETIC else None
        failed += found is None
        return -1 if found is None else found[0]

    unsure = [0]  # how deep the scan is inside a `((` that isn't arithmetic (a subshell in a subshell)

    def take_bodies(i: int, end: int, pending: _Pending) -> int:
        """At the line end ``command[i]``: find the pending bodies below it; where to read on."""
        j = i + 1
        for number, word, strip_tabs in pending:
            body = _heredoc_body(command, j, end, word, strip_tabs)
            if body is None and _STATE["bash"] and end < len(command):
                body = end, end  # bash 3.2 ended its `$(…)` inside it: what there is of it is its body
            if body is not None:  # else unterminated: the rest stays in the text, still scanned as commands
                cuts[number] = (j, *body)
                j = body[1]
        pending.clear()
        return j

    def take_late(start: int, end: int, late: list[tuple[int, int]]) -> None:
        """Add to ``late`` for the ``$(…)`` whose text is ``command[start:end]``."""
        gone = [(a, after) for a, _stop, after in cuts.values() if a >= start] + [x for x in late if x[0] >= start]
        text, pieces, at = "", [(0, start)], start  # what is left, and where each piece of it comes from
        for a, after in sorted([*gone, (end, end)]):
            if a > at:
                pieces.append((len(text), at))
                text += command[at:a]
            at = max(at, after)
        close = _bash_close(text + ")", 0, ")")[0]
        if close < len(text):
            put, came = next(piece for piece in reversed(pieces) if piece[0] <= close)
            late.append((came + close - put, end))
        elif close > len(text):
            _STATE["capped"] = True  # bash ended it in what is a string or a group once its bodies are cut out

    def scan(i: int, end: int, quoted: bool, pending: _Pending) -> None:
        """Read ``command[i:end]`` as commands, or as what double quotes or a ``${…}`` hold (``quoted``). A ``$(…)``
        or backtick body gets a ``pending`` of its own: a here-document still open when it ends has no body."""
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
                scan(i + 1, close, False, [])
                i = close + 1
            elif quoted:
                if command.startswith("$((", i) and (close := arithmetic_end(i + 1)) >= 0:
                    scan(i + 3, min(close, end), True, [])  # `"$((1<<2))"`: a shift
                    i = min(close + 1, end)
                elif command.startswith("$(", i):
                    close = _close(command, i + 2, ')"')
                    if _STATE["bash"] and end < min(close, len(command)):
                        _STATE["capped"] = True  # a comment takes the string's end in: bash runs the lines below
                    close = min(close, end)
                    scan_commands(i + 2, close, close < end)
                    i = close
                i += 1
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
                    scan(i + 1, close, True, pending)
                    i = close + 1
                else:
                    i += 1  # never closed: no string
            elif command.startswith("((", i) and (close := arithmetic_end(i)) >= 0:
                scan(i + 2, min(close, end), True, [])  # `<<` in it is a shift
                i = min(close + 2, end)
            elif c == "[" and previous == "$" and (close := _close_at(command, i + 1, "]")[0]) < end:
                scan(i + 1, close, True, [])  # `$[…]`: arithmetic too
                i = close + 1
            elif command.startswith("((", i) and not (previous and previous in "$<>"):
                # A `((` that isn't arithmetic: zsh reads two subshells, and a here-document's body below its
                # line; bash and sh re-parse it without one and run those lines as commands (#911 review, round 9,
                # K1). A here-document in it gets no body, so the command is refused (_unended_heredoc).
                close = min(_close(command, i + 1, ")"), end)
                unsure[0] += 1
                try:
                    scan(i + 1, close, False, pending)
                finally:
                    unsure[0] -= 1
                i = close + 1
            elif (c == "(" and previous and previous in "$<>") or (c == "{" and previous == "$"):
                # A subshell's here-documents take their bodies below its line, like any command's: it is read on.
                close = min(_close(command, i + 1, ")" if c == "(" else "}"), end)
                if c == "{":
                    scan(i + 1, close, True, [])
                else:
                    scan_commands(i + 1, close, close < end)
                i = close + 1
            elif c == "#" and _comment_may_start(command, i, " \t\n;&|("):
                j = command.find("\n", i, end)
                i = end if j < 0 else j
            elif c == "<" and (m := _HEREDOC.match(command, i)):
                tag = _heredoc_tag(command[:end], m.end())
                if tag is None:
                    _STATE["capped"] = True  # no telling which lines are its body
                    i = m.end()
                    continue
                if not _in_bracket_word(command, i) and not unsure[0]:
                    pending.append((len(ops), tag[1], bool(m[1])))
                # else no body: the gate can't tell an assignment's subscript (`a[1<<EOF]=1`) from a
                # here-document (`echo a[1<<EOF]`), nor which shell reads a `((` subshell's, and refuses it
                # (_unended_heredoc)
                ops.append((i, tag[0], tag[2]))
                i = tag[0]
            else:
                dollars = before + 1 if c == "$" else 0
                last = c
                i += 1

    def scan_commands(start: int, end: int, closed: bool) -> None:
        known = len(cuts)
        scan(start, end, False, [])
        if late is not None and closed and _STATE["bash"] and len(cuts) > known:
            take_late(start, end, late)

    scan(0, len(command), False, [])
    return [(*op, *cuts.get(number, (-1, -1, -1))) for number, op in enumerate(ops)]


def heredoc_text(command: str, at: int, body: int, body_end: int) -> str:
    """A here-document's body as the shell hands it to its command: a ``<<-`` one (its operator at ``at``) with
    each line's leading tabs stripped, so ``\t.read F`` is a line that starts with ``.`` (#911 review, round 7). The
    operator may carry its fd (``0<<-``)."""
    text = command[body:body_end]
    if re.match(r"\d*<<-", command[at:]):
        text = "\n".join(line.lstrip("\t") for line in text.split("\n"))
    return text


def _joined(command: str) -> str:
    """:func:`scout.kb.raw_read.join_continuations`, with the body of a here-document whose tag is quoted left as
    written: a backslash is text there, so a last line that ends in one does not take the tag's line with it. Bash 3.2
    does join such lines in a ``$(…)``, so its reading joins them, and is asked for where there are any."""
    from scout.kb import raw_read

    plain = raw_read.join_continuations(command)
    if _STATE["bash"] or "\\\n" not in command:
        return plain
    kept = command
    for _start, _end, expands, body, _stop, after in reversed(_heredocs(command, even_dollars_escape=False)):
        if not expands and body >= 0:
            kept = kept[:body] + kept[body:after].replace("\\\n", "\\\0\n") + kept[after:]
    if kept != command and "\0" not in command:
        joined = raw_read.join_continuations(kept)
        bodies = [(d[3], d[5]) for d in _heredocs(joined, even_dollars_escape=False) if not d[2]]
        if all(any(a <= m.start() < b for a, b in bodies) for m in re.finditer("\0", joined)):
            _STATE["differs"] = True
            return joined.replace("\0", "")
    return plain  # joined, it may be no here-document after all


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
    """The index of what closes a ``kind`` (``)``, a backtick, ``"`` or ``}``) opened just before ``i``, else
    ``len(s)``: see :func:`_close_at`. A form it can't place fails the command closed, a read and a write alike."""
    end, odd = _close_at(s, i, kind)
    if odd:
        _STATE["capped"] = True
        if end == len(s) and s.count("((", i) >= _MAX_NO_ARITHMETIC:
            _STATE["unclosed"] = True
    return end


# How far bash 3.2's ends may be looked for in one command, in characters: each `$(` is scanned to its own end.
_MAX_BASH_SCAN = 2_000_000


def _close_at(s: str, i: int, kind: str) -> tuple[int, bool]:
    """Where what opened just before ``i`` closes in the shell whose reading is being judged (``_STATE["bash"]``:
    bash 3.2's, else zsh's), else ``len(s)``, and whether that can't be told. Where the two shells end it at
    different places the command is judged by both (``_STATE["differs"]``: :func:`run_escape`,
    :func:`_run_escape`)."""
    zsh = _zsh_close(s, i, kind)
    if zsh[1] and not _STATE["bash"]:
        return zsh  # refused, whatever bash makes of it
    bash = _bash_close(s, i, kind)
    if _STATE["bash_scan"] > _MAX_BASH_SCAN or (_STATE["bash"] and _COMMENT_GOES_ON.search(s, i, bash[0])):
        return bash[0], True
    _STATE["differs"] = _STATE["differs"] or bash[0] != zsh[0]
    return bash if _STATE["bash"] else zsh


# A comment in a substitution whose line ends in a backslash: bash 3.2 drops the line break before it reads the
# comment, which then takes the next line in (a here-document's operator too). Refused in either reading.
_COMMENT_GOES_ON = re.compile(r"(?:(?<=[\s;&|()])|^)#[^\n]*\\\n")
_BASH_KINDS = {")": "()", ')"': "()", "((": "()", "}": "{}", '}"': "{}", "]": "[]", '"': '""', "`": "``"}


@functools.lru_cache(maxsize=4096)
def _bash_close(s: str, i: int, kind: str) -> tuple[int, bool]:
    """:func:`_close_at` as bash 3.2 (macOS's /bin/bash) reads it, which is always sure."""
    pair = _BASH_KINDS[kind]
    end = min(_bash_end(s, i, pair[0], pair[1], comments=kind[0] == ")", quoted=kind == '}"'), len(s))
    _STATE["bash_scan"] += end - i
    return end, False


def _bash_end(
    s: str, i: int, opening: str, closing: str, *, comments: bool = False, quoted: bool = False, escapes: bool = False
) -> int:
    """bash 3.2's own scan for the ``closing`` character (its parser's ``parse_matched_pair``): it counts ``opening``
    and ``closing``, skips quoted strings, and knows no ``case``, here-document or ``${…}`` inside a ``$(…)``.

    ``comments``: a ``#`` after a blank, escaped or not, or first of all, starts one (only in an unquoted ``$(…)``).
    ``quoted``: double quotes are around it. ``escapes``: a ``$'…'``. The index after ``s`` or beyond: never closed.
    tests/unit/test_bash_end.py checks it against the real shell."""
    n, first, count = len(s), i, 1
    pair = opening != closing
    before = ""  # the last character bash kept: an escaped line break is dropped
    dollar = escaped = comment = False
    while i < n:
        c = s[i]
        if c == "\\" and not escaped and s.startswith("\n", i + 1) and (opening != "'" or escapes):
            first += 2 * (i == first)
            i += 2
            continue
        i += 1
        if comments and c == "#" and (i - 1 == first or before in " \t\n"):
            comment = True
        if comment or escaped:
            comment, escaped, before = comment and c != "\n", False, c
            continue
        if c == closing:
            count -= 1
            if not count:
                return i - 1
        elif pair and c == opening and (c != "{" or dollar):
            count += 1
        before = c
        if opening == "'":
            escaped = escapes and c == "\\"
            continue
        escaped = c == "\\"
        inner = quoted or opening == '"'
        if (pair and c in "'\"`") or (opening == '"' and c == "`"):
            i = _bash_end(s, i, c, c, quoted=inner, escapes=dollar and c == "'") + 1
        elif not pair and opening != "`" and dollar and c in "({[":
            i = _bash_end(s, i, c, ")}]"["({[".index(c)], quoted=inner and c != "(") + 1
        dollar = c == "$"
    return i


@functools.lru_cache(maxsize=4096)
def _zsh_close(s: str, i: int, kind: str) -> tuple[int, bool]:
    """:func:`_close_at` as zsh reads it.

    ``kind``: ``)`` for commands (``$(…)``, ``<(…)``), ``(`` for a group of words (an array, a glob), ``((`` and
    ``]`` for arithmetic, ``}`` for a ``${…}``, ``)"`` and ``}"`` for one inside double quotes, ``"`` and a backtick.
    Quotes, nested substitutions, comments, here-documents and a ``case``'s patterns are skipped the way zsh does. A
    backtick substitution is the exception: nothing inside it hides the backtick that ends it."""
    n = len(s)
    if kind == "`":  # the shell ends it at the next backtick with no backslash before it, inside quotes or not
        while i < n and s[i] != "`":
            i += 2 if s[i] == "\\" else 1
        return min(i, n), False
    if kind[0] == ")":
        arithmetic = _zsh_arithmetic(s, i - 1) if s.startswith("((", i - 1) else None
        if arithmetic:  # `$((…))`, which the shell tries first
            return arithmetic[0] + 1, arithmetic[1]
        return _close_commands(s, i)
    closing = ")" if kind[0] == "(" else kind[0]
    opening = {"(": "(", "((": "(", "}": "{", "]": "["}.get(kind)  # plain ones nest, but not inside double quotes
    quoted = kind in ('"', '}"', "((", "]")  # a `'` is text there
    depth, odd = 0, False
    while i < n:
        c = s[i]
        if c == closing and not depth:
            return i, odd
        inner = _opens(s, i, quoted)
        if inner is not None:
            end, inner_odd = _zsh_close(s, *inner)
            odd = odd or inner_odd
            i = end + 1
        elif c == "\\":
            i += 2
        elif c == "'" and not quoted:
            i = _after_single(s, i)
        elif c == "#" and kind == "(" and (_comment_may_start(s, i, " \t\n") or s.endswith("=(", 0, i)):
            i = _line_end(s, i)  # a comment; `(#i)x` is a glob flag
        else:
            depth += (c == opening) - (c == closing)
            i += 1
    return n, odd or kind[0] == "}"


# How many `((` that turn out to be no arithmetic one text may hold: each is looked for to the end of the text.
_MAX_NO_ARITHMETIC = 64


def _arithmetic(s: str, i: int) -> tuple[int, bool] | None:
    """Where the ``))`` of the ``((…))`` at ``i`` starts, and whether that can't be told; None when it is no
    arithmetic. In the reading being judged, as :func:`_close_at`."""
    zsh, bash = _zsh_arithmetic(s, i), _bash_arithmetic(s, i)
    _STATE["differs"] = _STATE["differs"] or (zsh and zsh[0]) != (bash and bash[0])
    return bash if _STATE["bash"] else zsh


def _bash_arithmetic(s: str, i: int) -> tuple[int, bool] | None:
    end = _bash_close(s, i + 2, "((")[0] if s.find("))", i + 2) >= 0 else len(s)
    return (end, False) if s.startswith("))", end) else None


@functools.lru_cache(maxsize=4096)
def _zsh_arithmetic(s: str, i: int) -> tuple[int, bool] | None:
    """:func:`_arithmetic` as zsh reads it. A quote is text there, and a ``[`` needs its ``]``: where that fails it
    reads commands (``$((echo "(" …); …)``), so with a quote, a backslash or a bracket inside both readings must end
    alike."""
    if s.find("))", i + 2) < 0:
        return None  # never closed, and a search of each `(` in a long run of them would be slow
    end, odd = _zsh_close(s, i + 2, "((")
    if not s.startswith("))", end):
        return None
    if not odd and any(c in "'\"\\[]" for c in s[i + 2 : end]):
        other, odd = _close_commands(s, i + 1)
        odd = odd or other != end + 1
    return end, odd


def _opens(s: str, i: int, quoted: bool) -> tuple[int, str] | None:
    """What opens at ``i`` inside words, quoted or not: its first index and :func:`_close_at`'s kind, else None."""
    if s.startswith("$(", i):
        return i + 2, ')"' if quoted else ")"
    if s.startswith("${", i):
        return i + 2, '}"' if quoted else "}"
    return (i + 1, s[i]) if s[i] in '"`' else None


def _after_single(s: str, i: int) -> int:
    """The index after the single-quoted string at ``i``; ``$'…'`` takes escapes (``$$'…'`` too, as zsh reads it)."""
    escapes = _dollar_run(s, i) > 0
    j = i + 1
    while j < len(s) and s[j] != "'":
        j += 2 if escapes and s[j] == "\\" else 1
    return j + 1


def _dollar_run(s: str, i: int) -> int:
    """How many unescaped ``$`` come directly before ``s[i]``."""
    j = i
    while j > 0 and s[j - 1] == "$":
        j -= 1
    return max(i - j - _escaped(s, j), 0)  # after an odd number of backslashes the first `$` is a character


def _comment_may_start(s: str, i: int, after: str) -> bool:
    """Whether ``s[i]`` starts a word: nothing, or one of ``after``, comes before it. An escaped blank is part of the
    word (``a\\ #b``), and an escaped line break is no character at all."""
    while i > 1 and s[i - 1] == "\n" and _escaped(s, i - 1):
        i -= 2
    return i == 0 or (s[i - 1] in after and not _escaped(s, i - 1))


def _line_end(s: str, i: int) -> int:
    end = s.find("\n", i)
    return len(s) if end < 0 else end


@dataclass
class _Case:
    """An open ``case``, for :class:`_Places`."""

    # "word": what it matches comes next; then "in"; "start": a pattern list or the closing word comes next;
    # "list": inside a pattern list; "body": a branch's commands.
    part: str = "word"
    braces: bool = False  # zsh's `case x { … }`
    groups: int = 0  # the brace groups open in its branch


class _Places:
    """Where the next word of a command text stands, as zsh's lexer tells: whether it may be a reserved word, and
    which part of which ``case`` it is in, so :func:`_close_commands` knows a pattern's ``)`` from a closing one."""

    def __init__(self) -> None:
        self.command = True  # a command word comes next, where `case` and `esac` are reserved words
        self.sure = True  # nothing since the last separator but keywords: no assignment, redirect or `(…)`
        self.target = False  # a redirect's file comes next
        self.argument = 0  # the words since a `case` that stands as an argument (`echo case x in`), itself included
        self.naming = False  # after `function`: names, until its `{` or `()`
        self.closed = False  # the last word was a `}`, so `always` may follow
        self.cases: list[_Case] = []
        self.odd = False  # a form whose end can't be placed

    @property
    def part(self) -> str:
        return self.cases[-1].part if self.cases else "body"

    def separator(self, *, line: bool = False) -> None:
        """After ``;``, ``&``, ``|`` or a line break: a command starts, but not between a case's own words."""
        if self.part == "body":
            self.command, self.sure, self.target, self.naming, self.closed = True, True, False, False, False
            if not (line and self.argument == 2):  # a `case x` may have its `in` on a later line
                self.argument = 0

    def unsure(self) -> None:
        """After a ``(…)`` or a ``}``: zsh's short forms put a command right there (``for x (a b) case …``)."""
        self.command, self.sure, self.naming = True, False, False

    def word(self, word: str) -> None:
        case = self.cases[-1] if self.cases else _Case("body")
        if self.target:
            self.target = False
        elif case.part == "word":
            case.part = "in"
        elif case.part == "in":
            case.part, case.braces = "start", word == "{"
            self.odd = self.odd or word not in ("in", "{")
        elif case.part == "start":
            if word.rstrip("}") == "esac" or (word == "}" and case.braces):
                self._close_case()
            else:
                case.part = "list"
        elif case.part == "body":
            # A brace form's own `}` can't be told from one glued to a word.
            self.odd = self.odd or (case.braces and word not in ("{", "}") and any(c in word for c in "{}"))
            self._command_word(word.lstrip("{") or "{", case)

    def _close_case(self) -> None:
        self.cases.pop()
        self.command = False

    def _command_word(self, word: str, case: _Case) -> None:
        closed, self.closed = self.closed, word == "}"
        if word == "}":  # zsh ends a group with it where a command could not start too (`{ true }`)
            if case.braces and not case.groups:
                self._close_case()
            else:
                case.groups -= 1
                self.unsure()
            return
        if self.naming:
            self.odd = self.odd or word == "case"
            if word != "{":
                return
            self.command, self.sure, self.naming = True, True, False
        if self.argument or (word == "case" and not self.command):
            self.argument += 1
            # `echo case x in x)`: an argument as far as this reader knows, but zsh has short forms it doesn't.
            self.odd = self.odd or (self.argument == 3 and word in ("in", "{"))
        if not self.command:
            return
        self.argument = 0
        if word == "case":
            self.odd = self.odd or not self.sure
            self.cases.append(_Case())
        elif word == "function":
            self.command, self.naming = False, True
        elif closed and word == "always":
            self.sure = True
        elif self.cases and word.rstrip("}") == "esac":
            self._close_case()
        elif word in _CASE_LEAD:
            case.groups += word == "{"
        elif _ASSIGN_ANY.match(word):
            self.sure = False
        else:
            self.command = False


_REDIRECT_RUN = re.compile(r"<<(?!<)|&?[<>]+[&|!]?")  # `<<!`: the `!` starts the tag
_NO_PARAMETERS = re.compile(r"\([ \t]*\)")


def _close_commands(s: str, i: int) -> tuple[int, bool]:
    """:func:`_zsh_close` for commands: the ``)`` that is neither a ``case`` pattern's nor inside anything."""
    n = len(s)
    at = _Places()
    outer: list[_Places] = []  # the commands around each open subshell
    odd = False
    failed = 0  # the `((` that were no arithmetic
    start = -1  # where the word being read starts, or -1 between words
    pending: list[tuple[str, bool]] = []

    def past(opened: int, kind: str) -> int:
        nonlocal odd
        end, inner_odd = _zsh_close(s, opened, kind)
        odd = odd or inner_odd
        return end + 1

    while i < n:
        c = s[i]
        if c in "<>" and s.startswith("(", i + 1):  # `<(…)`, `>(…)`: part of a word
            start = i if start < 0 else start
            i = past(i + 2, ")")
            continue
        redirect = _REDIRECT_RUN.match(s, i) if c in "<>&" else None
        if start >= 0 and (redirect or c in " \t\n;&|)"):
            if not (redirect and s[start:i].isdigit()):  # `2>f`: the 2 is no word
                at.word(s[start:i])
            start = -1
        if redirect:
            at.sure = at.sure and not at.command
            heredoc = _HEREDOC.match(s, i) if redirect[0] == "<<" else None
            tag = _heredoc_tag(s, heredoc.end()) if heredoc else None
            if heredoc is None or tag is None:
                odd = odd or heredoc is not None
                at.target = True
                i = redirect.end()
                continue
            if not _HD_MARK.fullmatch(tag[1]):  # a marker's body is cut out already: no lines to skip
                pending.append((tag[1], bool(heredoc[1])))
            i = tag[0]
        elif c in " \t":
            i += 1
        elif start < 0 and s.startswith("\\\n", i):
            i += 2
        elif c == ")" and at.part in ("start", "list"):
            at.cases[-1].part = "body"
            at.separator()
            i += 1
        elif c == ")":
            odd = odd or at.odd or bool(at.cases)
            if not outer:
                return i, odd
            at = outer.pop()
            at.unsure()
            i += 1
        elif c == ";" and at.cases and at.part == "body" and s[i + 1 : i + 2] in (";", "&", "|"):
            at.cases[-1].part, at.cases[-1].groups = "start", 0
            i += 2
        elif c in "\n;&|":
            at.separator(line=c == "\n")
            i += 1
            if c == "\n" and pending:
                i = _skip_bodies(s, i, pending)
                pending = []
        elif c == "#" and start < 0:
            i = _line_end(s, i)
            odd = odd or s.endswith("\\", 0, i)  # see _COMMENT_GOES_ON
        elif c == "(" and start < 0 and at.part == "start":
            i = past(i + 1, "(")  # a pattern list in parentheses, unless more of it follows: `(a|b)*)`
            at.cases[-1].part = "list" if s.startswith(")", i) else "body"
            at.odd = at.odd or s[i : i + 1] not in ("", " ", "\t", "\n", ";", ")")
            at.separator()
        elif c == "(" and at.part == "body" and s[i - 1] != "=" and (m := _NO_PARAMETERS.match(s, i)):
            start = -1  # `f() case …`, `f () …`, `() { … }`
            at.separator()
            i = m.end()
        elif c == "(" and start < 0 and at.part == "body" and at.command:
            arithmetic = _zsh_arithmetic(s, i) if s.startswith("((", i) else None
            if arithmetic:
                odd = odd or arithmetic[1]
                at.unsure()
                i = arithmetic[0] + 2
            else:
                failed += s.startswith("((", i)
                if failed > _MAX_NO_ARITHMETIC:
                    return n, True
                outer.append(at)
                at = _Places()
                i += 1
        elif c == "(" and start < 0 and at.part == "body":
            i = past(i + 1, "(")
            at.argument += at.argument > 0
            at.unsure()
        else:
            start = i if start < 0 else start
            inner = _opens(s, i, False)
            if inner is not None:
                i = past(*inner)
            elif c == "(":
                i = past(i + 1, ")" if s[start:i] == "=" else "(")  # `=(…)`; `a=(…)`, `x(a|b)`
            elif c == "'":
                i = _after_single(s, i)
            else:
                i += 2 if c == "\\" else 1
    return n, True  # never closed: no telling what follows it


def _skip_bodies(s: str, i: int, pending: list[tuple[str, bool]]) -> int:
    for word, strip_tabs in pending:
        while i < len(s):
            end = s.find("\n", i)
            line = s[i : end if end >= 0 else len(s)]
            i = len(s) if end < 0 else end + 1
            if (line.lstrip("\t") if strip_tabs else line) == word:
                break
    return i


_PLAIN_BRACES = re.compile(r"""\$\{[^\s#;&|()<>'"`\\{}]*\}""")


def _substitutions(s: str, *, quotes: bool = True) -> list[tuple[int, int, int, int]]:
    """The outermost ``$( … )``, backtick, ``<( … )`` / ``>( … )`` and zsh's ``=( … )`` in ``s``: (start, end, body
    start, body end).

    Found outside single quotes, and inside double quotes too: ``"$(…)"`` runs its command all the same.
    ``quotes=False`` for an unquoted here-document's body, where quotes and ``#`` are only text.
    """
    spans: list[tuple[int, int, int, int]] = []
    n, i, in_dq = len(s), 0, False
    text_until = failed = 0

    def close(at: int, kind: str) -> int:
        end = _close(s, at, kind)
        return min(end, text_until) if _STATE["bash"] and at <= text_until else end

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
        elif c == "#" and i >= text_until and _comment_may_start(s, i, " \t\n;&|()"):
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if quotes and i >= text_until and s.startswith("${", i):  # a `#` in it is text (_quote_scan)
            end = _close_at(s, i + 2, '}"' if in_dq else "}")[0]
            text_until = end if end < n else text_until
            if _dollar_run(s, i) % 2 and not _PLAIN_BRACES.match(s, i):
                _STATE["capped"] = True  # `$${x #}`: zsh reads a `${…}`, bash its `$$` and a `{`
        elif quotes and i >= text_until and s.startswith("$[", i) and _dollar_run(s, i + 1) % 2:
            end = _close_at(s, i + 2, "]")[0]  # `$[1 #]`: arithmetic, no comment (#911 review, round 9)
            text_until = end if end < n else text_until
        elif quotes and i >= text_until and not in_dq and s.startswith("((", i):
            arithmetic = _arithmetic(s, i) if failed < _MAX_NO_ARITHMETIC else None
            failed += arithmetic is None
            text_until = arithmetic[0] if arithmetic else text_until
            if failed == _MAX_NO_ARITHMETIC:
                _STATE["capped"] = _STATE["unclosed"] = True
            elif arithmetic and arithmetic[1]:
                _STATE["capped"] = True
        if s.startswith("$(", i):
            end = close(i + 2, ')"' if in_dq else ")")
            spans.append((i, min(end + 1, n), i + 2, end))
            i = end + 1
        elif c == "`":
            end = close(i + 1, "`")
            spans.append((i, min(end + 1, n), i + 1, end))
            i = end + 1
        elif quotes and not in_dq and c in "<>" and s.startswith("(", i + 1) and (i == 0 or s[i - 1] not in "<>"):
            end = close(i + 2, ")")
            spans.append((i, min(end + 1, n), i + 2, end))
            i = end + 1
        elif quotes and not in_dq and c == "=" and s.startswith("(", i + 1) and _equals_starts_word(s, i):
            # zsh's `=(…)` starting a word: a file holding the command's output (`sh =(printf …)`); `a=(…)` is
            # an array.
            end = close(i + 2, ")")
            spans.append((i, min(end + 1, n), i + 2, end))
            i = end + 1
        else:
            i += 1
    return spans


def _qualifier_runs_code(inner: str) -> bool:
    """Whether ``inner``, a group glued to a word, may be zsh glob qualifiers that run code: any ``e`` or ``+``
    (``e:cmd:`` with any delimiter, ``+fn``, the sort keys ``oe:…:`` and ``o+fn``), which the shell runs for each
    name and the walk never sees, and any ``[…]`` holding more than digits, ``,`` and ``-`` (a subscript is
    arithmetic: ``([v])`` or ``(om[v])`` with ``v='a[$(cmd)]'`` runs ``cmd``; review of #1036, round 18). The
    digits are ASCII: zsh may read ``[٣]`` or ``[１]`` as a variable (round 19). Read by character, never by the
    qualifier grammar (rounds 16 and 17): it also refuses a harmless ``(mh+1)`` or an odd group like
    ``docs/(readme)``, which runs don't write. A group with a `|` is a glob group, not qualifiers, except
    EXTENDED_GLOB's explicit ``(#q…)``, whose ``e`` may hold one (``(#qe:cmd|true:)``)."""
    if "|" in inner and not inner.startswith("#q"):
        return False
    return "e" in inner or "+" in inner or re.search(r"\[(?![0-9,-]*\])", inner) is not None


# A word shaped like an array's assignment (`a=(x y)`, `a+=(z)`, `a[k]=(…)`), up to its `=`; what comes before it
# in its command (reserved words, other assignments, a declaration builtin and its options). ASCII names only:
# zsh in the C locale reads `aé=(e:cmd:)` as a pattern and runs its qualifier (review of #1036, round 19).
_ARRAY_ASSIGNMENT = re.compile(r"(?:^|[\s;&|(`])([A-Za-z_]\w*(?:\[[^\]\s]*\])?\+?=)$", re.ASCII)
_ASSIGNMENT_HEAD = re.compile(
    r"\s*(?:(?:then|do|else|elif|if|while|until|time|!|coproc|nocorrect)\s+)*"
    r"(?:(?:typeset|declare|local|export|readonly|integer|float)\s.*"
    r"|(?:[A-Za-z_]\w*(?:\[[^\]\s]*\])?\+?=\S*\s+)*)",
    re.S | re.ASCII,
)


def _array_assignment(before: str) -> bool:
    """Whether the `(` after ``before`` (masked text ending in `NAME=`) opens an array's list: the word is in
    command position (after nothing, reserved words or other assignments) or an argument of a declaration that
    zsh parses as a reserved word (`a=(x y)`, `declare -a a=(…)`, `options+=([k]=on)`): never after `builtin` or
    `command` (which make it a plain command whose words are globbed), nor `private` (a module's builtin), nor
    glued to a brace (`{a=(…),b}`, `}a=(…)`; review of #1036, round 17). Anywhere else `NAME=(…)` is a glob
    pattern and the `(` its qualifier (`echo a=(+f)` runs `f` once a file `a=` exists; review of #1036, round 16)."""
    m = _ARRAY_ASSIGNMENT.search(before)
    if m is None:
        return False
    head = re.split(r"[;&|\n`({}]", before[: m.start(1)])[-1]
    return _ASSIGNMENT_HEAD.fullmatch(head) is not None


def _equals_starts_word(text: str, i: int) -> bool:
    """Whether the ``=`` at ``text[i]``, before a ``(``, starts a word, so ``=(…)`` is zsh's process substitution
    (`diff =(ls) =(ls)`, `cat <=(…)`). Anywhere else the `(` is a glob group or qualifier glued to a pattern that ends
    in `=` (`docs/a.md~x=(P:--pre=bash:)` with EXTENDED_GLOB), and :func:`_zsh_groups` rewrites and marks it (review
    of #1036, round 16). A backquote before it never counts: whether it opens or closes is the caller's to tell."""
    return i == 0 or text[i - 1] in " \t\n;&|(<>"


def _segments_with_ops(command: str) -> list[tuple[str, str]]:
    """Each segment of ``command`` (see :func:`_segments`) with the operator before it ("" for the first)."""
    masked = _mask_quoted(command)
    out: list[tuple[str, str]] = []
    at, op = 0, ""
    for m in _SEGMENTS.finditer(masked):
        if m[0] == "\n" and op in ("|", "|&", "&&", "||") and not command[at : m.start()].strip():
            # `a |` NEWLINE `b` (a blank or comment line between too): the line ends inside the pipeline or the
            # list, so `b` is its next member, its text taking the line break.
            continue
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
        if m[1] in ("<", "<>", "<&"):
            reads.extend(words)  # `<>` opens its file for reading too (`sh <> <(…)` runs what it prints)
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


def _foreign_assignment(words: list[str]) -> bool:
    """Whether a word where a command's name or assignments go has a non-ASCII character before its first ``=``
    (``é=1 rg …``, ``x=1 aé=x rg …``, ``command é=1 rg …``): zsh reads it as an assignment under UTF-8 (and bash
    3.2 reads ``ê=1`` as one, its bytes Latin-1 letters), and as a program name in the C locale, so which word is
    the program depends on the locale. The gate's readers take it as an unknown program and judge nothing after
    it; the command fails closed instead (review of #1036, round 20)."""
    head, value = True, False
    for word in words:
        if word in _COMMAND_START:
            head, value = True, False
            continue
        if not head:
            continue
        if value:
            value = False  # `exec -a NAME`'s name
            continue
        if word in _COMMAND_START_WORDS or word in ("exec", "-", "nocorrect", "coproc") or word.startswith("-"):
            value = word == "-a"
            continue
        if _ASSIGN_WORD.match(word):
            continue
        name = word.partition("=")[0]
        if name != word and not name.isascii():
            return True
        head = False
    return False


def _unplaced_program(words: list[str]) -> bool:
    """Whether the gate's readers may take another word of a command for its program than the shell does (review of
    #1036, rounds 21 and 22), at each place it names one (:func:`_command_word_indexes`): a word a glob group or
    qualifier rewrote (zsh globs a command's name too: ``touch rgx; rgx(:s/x//) …`` runs rg, as
    ``env x=(:s/x=/rg/) …`` does), also among a runner's options, where one that goes moves the program
    (``nice -n gone(N) 5 rg …`` runs rg), or one with an `=` that env sets and no shell name starts
    (``env a.b=1 =rg …``, ``env 'x y=1' r?g …``): each reader of env's words knows a shell's assignments only and
    stops there. An ``env -S`` value's words come first among env's (``env -S 'a.b=1' rg …``). Such a command fails
    closed."""
    rewritten = _STATE["paren_words"] | _STATE["gone_words"]
    for i in _command_word_indexes(words):
        if words[i] in rewritten or re.fullmatch(r"~\w+", words[i]):
            return True  # zsh's `~r` is the path in `r` (`r=/bin/rg; ~r …`); as a home folder it is no program
        name = _runner_name(words[i])
        past = _runner_end(words, i) if name in _RUNS_NEXT else None
        if past is None:
            continue
        if any(word in rewritten for word in words[i : past[0]]):
            return True
        if name != "env":
            continue
        rest = words[past[0] :]
        for flag, value in past[1]:
            if flag in ("-S", "--split-string") and value:
                if _unplaced_program(["env", *_tokens(value.replace("\\_", " ")), *rest]):
                    return True
        for word in rest:
            assigns = _ASSIGN_ANY.match(word) is not None
            if word in rewritten or (not assigns and "=" in word[1:]):
                return True
            if not assigns:
                break
    return False


# The last letters of the options of a program that runs code whose value may be the next word (`sed -ne`, `awk -F`),
# for those whose operands a run often globs. Any other's option may take one, but for a shell's and Python's
# (:func:`_next_options`).
_CODE_VALUES = {"sed": "efils", "awk": "fFveilE"}
# What a rewritten word holds of a qualifier that may make it any text: a modifier (`(:s/x/-c/)`) or `(P:-c:)`.
_REWRITES_TEXT = re.compile(r"[:P]")


def _rewrites_text(word: str) -> bool:
    """Whether ``word`` held a glob group whose qualifier may rewrite it (not only a parameter's flags)."""
    return word in _STATE["group_words"] and _REWRITES_TEXT.search(word) is not None


# Where a program's own options stand: whether its next word may be one, whether that word may be the value of the
# option before it, and whether that value ends them (`python3 -c CODE`, `-m MODULE`: what follows is `sys.argv`).
_OptionsState = tuple[bool, bool, bool]


def _next_options(kind: str, word: str, state: _OptionsState) -> _OptionsState:
    """The state after ``word``. An operand ends the options, and so do ``--``, Python's ``-c`` and ``-m`` and a
    shell's ``-c CODE``; ``perl -e CODE``, ``ruby -e`` and ``node -e`` read more options after their code. A word that
    may be a value or an option is read as both."""
    options, after, last = state
    if not options or (after and last):
        return False, False, False
    if len(word) < 2 or word[0] not in "-+":
        return after, False, False
    if word == "--":
        return after, False, False
    if word.startswith("--"):
        return True, True, False
    if kind == "shell":
        return True, "o" in word or "O" in word, False  # `-o pipefail`; `-c`'s code is the first operand
    if kind == "python":
        valued = re.search(r"[cmWXQ]", word)
        if valued is None:
            return True, False, False
        code, glued = valued[0] in "cm", valued.end() < len(word)
        return not (code and glued), not glued, code and not glued
    return True, kind not in _CODE_VALUES or word[-1] in _CODE_VALUES[kind], False


# The options of a program that runs code that take no value and run none, as a variable may hold them.
_PLAIN_OPTIONS = {
    "python": re.compile(r"-[bBdEIOqsSuv]+"),
    "perl": re.compile(r"-[anpwWtT]+"),
    "ruby": re.compile(r"-[wWv]+"),
    "sed": re.compile(r"-[nErsuz]+"),
    "awk": re.compile(r"-F[,:;|]"),
    "make": re.compile(r"-(?:[kBsnwqS]+|j\d+)"),
}


def _code_kind(name: str) -> str | None:
    """Which program that runs code ``name`` is (``shell``, ``python``, ``sed``…), or None for any other."""
    if name in _SHELLS:
        return "shell"
    if name.startswith("python"):
        return "python"
    kind = {"gsed": "sed", "gawk": "awk", "mawk": "awk", "nawk": "awk", "gmake": "make"}.get(name, name)
    return kind if kind in ("sed", "awk", "make") or _INTERPRETER.match(name) else None


def _plain_options_filled(words: list[str], literal: list[str]) -> list[tuple[list[str], list[str]]]:
    """``words`` and their ``literal`` twins with each variable that holds only plain options of a program that runs
    code put in, once for each value (``O=-u; python3 $O -c CODE`` is ``python3 -u -c CODE``), so the readers see
    what follows as they would without it. Any other is left, and :func:`_built_option` judges it."""
    for i in _command_word_indexes(words):
        kind = _code_kind(_runner_name(words[i])) or ""
        plain = _PLAIN_OPTIONS.get(kind)
        if plain is None:
            continue
        state: _OptionsState = (True, False, False)
        for j in range(i + 1, len(words)):
            if re.fullmatch(r"\$(?:\{\w+\}|\w+)", literal[j]) and state[0]:
                values = {tuple(parts) for parts in _filled_parts(literal[j])}
                if any(values) and all(plain.fullmatch(part) for parts in values for part in parts):
                    out: list[tuple[list[str], list[str]]] = []
                    for parts in sorted(values):
                        put = [*words[:j], *parts, *words[j + 1 :]], [*literal[:j], *parts, *literal[j + 1 :]]
                        out += _plain_options_filled(*put)
                        if len(out) > _MAX_OPTION_FILLS:
                            return [(words, literal)]  # left as written, which fails closed
                    return out
            state = _next_options(kind, words[j], state)
    return [(words, literal)]


_MAX_OPTION_FILLS = 64


def _may_go(word: str, literal: str) -> bool:
    """Whether NULL_GLOB may take ``word`` away: a glob, or a variable the command sets to one. One that only a
    ``for`` gives is a name by then, unless its list quotes it (``for E in 'gone*'``). One in double quotes
    (``sed -n "/$E/p"``) stays, whatever it holds."""
    if not _STATE["null_glob"] or word in _STATE["paren_words"]:
        return False
    if _globs(_EDITED.sub("$_", literal)) or word in _STATE["gone_words"]:  # or quoted, as in _without_flags
        return True
    if word in _STATE["quoted_words"]:
        return False
    names = re.findall(r"\$\{?[~=^]*(\w+)", literal)
    if any(re.search(rf"\$\{{{name}:{{0,2}}=[^{{}}]*[*?\[]", _STATE["command"]) for name in names):
        return True  # `: ${E:=gone*}`, whose value isn't filled in
    return any(map(_holds_glob_text, names)) and any(_globs(part) for value in _filled_parts(literal) for part in value)


def _holds_glob_text(name: str) -> bool:
    """Whether the command assigns ``name`` (``E='gone*'``), or loops it over a quoted glob."""
    command = _STATE["command"]
    if re.search(rf"(?<![\w$]){name}=", command):
        return True
    masked = re.sub(r"\\.", "\0\0", _mask_quoted(command), flags=re.S)
    lists = re.finditer(rf"\b(?:for|foreach|select)\s+{name}\s+(?:in\s|\()([^;\n]*)", command)
    return any(command[k] in "*?[" and masked[k] != command[k] for m in lists for k in range(m.start(1), m.end(1)))


def _goes_quietly(args: list[tuple[str, str]], kind: str) -> bool:
    """Whether the first of ``args`` may go (:func:`_may_go`) with nothing after it that the program would then read
    otherwise: only plain options, and other words that may go."""
    plain = _PLAIN_OPTIONS.get(kind)
    return _may_go(*args[0]) and all(
        _may_go(word, lit) or (plain is not None and plain.fullmatch(lit) is not None) for word, lit in args[1:]
    )


def _without_gone(words: list[str], literal: list[str]) -> list[tuple[list[str], list[str]]]:
    """``words`` and their ``literal`` twins, and what is left where a program that runs code loses its last words to
    NULL_GLOB (:func:`_goes_quietly`): ``echo CODE | bash gone*`` is ``echo CODE | bash``."""
    out = [(words, literal)]
    for i in _command_word_indexes(words):
        kind = _code_kind(_runner_name(words[i]))
        args = list(zip(words, literal, strict=True))
        for j in range(i + 1, len(words)) if kind is not None else ():
            if _goes_quietly(args[j:], kind or ""):
                left = [*args[:j], *(arg for arg in args[j:] if not _may_go(*arg))]
                out.append(([word for word, _ in left], [lit for _, lit in left]))
                break
    return out


def _built_option(words: list[str], literal: list[str]) -> bool:
    """Whether the shell may build, or a glob group or qualifier move, an option that gives a command's program
    another one to run, which the gate's readers then don't see (review of #1036, round 23): an action of ``find``
    or ``fd`` (``find docs {-exec,rg} …``, ``-exec(N)``, ``E=-exec; find docs $E …``), or the code of a shell, an
    interpreter, ``awk``, ``sed`` or ``make`` (``sh gone(N) -c '…'``, ``sh {-c,'…'}``). ``literal`` is ``words``
    with what quotes keep literal shielded. Such a command fails closed; a rewritten word where a starting point of
    find's goes (``find docs/*(/) …``), or after the operand that ends the options (``sed -n p docs/*(N)``), is
    none."""
    rewritten = _STATE["paren_words"] | _STATE["gone_words"]
    for i in _command_word_indexes(words):
        name = _runner_name(words[i])
        args = list(zip(words[i + 1 :], literal[i + 1 :], strict=True))
        finds = name in _FIND_NAMES or name in _FD_NAMES
        for k, (word, lit) in enumerate(args):
            unflagged = _without_flags(word, lit, finds)
            if unflagged is not None:
                args[k] = (_unshield(unflagged), unflagged)
        if finds:
            if _built_action(args, rewritten, name in _FD_NAMES):
                return True
            continue
        kind = _code_kind(name)
        if kind is None:
            continue
        state: _OptionsState = (True, False, False)
        for j, (word, lit) in enumerate(args):
            options = state[0]
            goes = options and _may_go(word, lit)
            if goes and not _goes_quietly(args[j:], kind):
                return True
            if word in rewritten and not goes and (options or _rewrites_text(word)):
                return True
            valued = lit[:1] == "-" and lit[1:2] in _GLUED_VALUES.get(kind, "") and lit[1:2] != ""  # `-F[,:]`, `-j$N`
            if options and (_BRACE_LIST.search(lit) or (not valued and _may_be_option(lit, kind))):
                return True
            if options and not valued and "$" in lit and _holds_option_glob(lit, kind, _globs_no_value(word, lit)):
                return True
            if goes:
                continue  # the next word may come where this one was (`sh gone* ?c rg*`)
            if options and "$" in lit and kind != "shell":  # `E=-e; perl $E '…'`; a shell's are filled in
                ends = []
                for parts in _filled_parts(lit):
                    at = state
                    for k, part in enumerate(parts):  # `python3 docs/$s`, `s='a.py --dry'`: the script's own option
                        if at[0] and re.match(r"-.", part) and not (valued and k == 0):
                            return True
                        at = _next_options(kind, part, at)
                    ends.append(at)
                state = (any(e[0] for e in ends), any(e[1] for e in ends), all(e[2] for e in ends))
            else:
                state = _next_options(kind, word, state)
    return False


def _options_put(variants: list[tuple[list[str], list[str]]]) -> tuple[list[tuple[list[str], list[str]]], bool]:
    """``variants`` as written, then each with its plain options put in (:func:`_plain_options_filled`) and what
    NULL_GLOB drops gone (:func:`_without_gone`); and whether the gate can't tell which program one of them runs, or
    the shell may build an option that names another (:func:`_built_option`)."""
    filled = [pair for words, literal in variants for pair in _plain_options_filled(words, literal)]
    if _STATE["null_glob"]:
        filled = [pair for words, literal in filled for pair in _without_gone(words, literal)]
    unplaced = any(_foreign_assignment(words) or _unplaced_program(words) for words, _literal in variants) or any(
        _built_option(words, literal) for words, literal in filled
    )
    return [*variants, *(pair for pair in filled if pair not in variants)], unplaced


# `${X:-word}`, `${X=word}`, `${X:+word}`: the word it may be.
_OTHER_WORD = re.compile(r"\$\{\w+:?[-=+]([^{}]*)\}")


def _globs_no_value(word: str, literal: str) -> bool:
    """Whether the shell takes the values in ``word`` as they are: its expansions are in double quotes, and no glob is
    outside them."""
    return word in _STATE["quoted_words"] and not _globs(_EDITED.sub("$_", literal))


def _holds_option_glob(literal: str, kind: str, quoted: bool) -> bool:
    """Whether a variable in ``literal`` may put in a glob a file's name matches that may be an option of ``kind``
    (``E='?c'; python3 $E CODE``, ``for a in ?c``, ``${X:-?c}``), or one with a qualifier, where zsh reads the value as
    a glob (``E='gone(N)'; python3 ${~E} …``). A value that is ``quoted`` is no glob: only one that starts as an
    option does counts."""
    parts = [part for value in _filled_parts(literal) for part in value]
    if quoted:
        return any(part.startswith("-") and _may_be_option(part, kind) for part in parts)
    if re.search(r"\$\{?[=^]*~", literal) and any("(" in part for part in parts):
        return True
    return any(_may_be_option(part, kind) for part in (_OTHER_WORD.sub(r"\1", literal), *parts))


def _built_action(args: list[tuple[str, str]], rewritten: set[str], fd: bool) -> bool:
    """Whether the shell may build an action among ``find``'s (or ``fd``'s) ``args`` (:func:`_built_option`): each
    word, and the word with what quotes keep literal shielded. Which word is a test's value, or one of a command's
    own words, is read from the words as written: the gate fails closed on what it can't fill in elsewhere only
    (``find docs -mtime -$N``, ``-exec head -$N {} \\;``)."""
    start = True  # among the starting points
    valued = running = False  # the value of the test before it; a word of the command an action runs
    for j, (word, lit) in enumerate(args):
        if not start and _may_go(word, lit):  # `-name gone* -name -exec rg …`: the words after it move up
            if any(w in (_FD_EXEC if fd else _FIND_EXEC) or _may_be_action(w, one, fd) for w, one in args[j + 1 :]):
                return True
        if word in rewritten and not _may_go(word, lit):
            if not start or _rewrites_text(word) or not re.match(r"[\w./~]", word):
                return True
        elif _may_be_action(word, lit, fd, valued=valued, running=running):
            return True
        start = start and not word.startswith("-")
        if running:
            running = not (word[:1] == ";" or word in ("\\;", "+"))
        elif valued:
            valued = False
        else:
            running = word in (_FD_EXEC if fd else _FIND_EXEC)
            valued = word in _FD_VALUES if fd else _find_takes_value(word)
    return False


def _find_takes_value(word: str) -> bool:
    """Whether ``word`` is one of find's tests or options that take the next word."""
    return word in _FIND_VALUES or word in _FIND_TESTS or word in _FIND_LIMITS or bool(_FIND_TIME_TEST.fullmatch(word))


def _filled_parts(literal: str) -> list[list[str]]:
    """The words the shell may make of one word (its quoted text shielded), for each value its variables can take: a
    value's blanks may split it, its own can't (they were quoted: ``sed "s/x/ -b $N/"``). zsh's ``${~v}``, ``$~v``
    and ``$=v`` are read as ``$v``."""
    kept = re.sub(r"\s", _QUOTED_BLANK, re.sub(r"\$(\{?)[~=^]+(?=\w)", r"$\1", literal))
    return [value.split() for value in _substitute(kept)]


def _may_be_action(word: str, literal: str, fd: bool, *, valued: bool = False, running: bool = False) -> bool:
    """Whether the shell may make find's (or ``fd``'s) argument ``word`` an action that runs a command, when it
    isn't one as written: a brace list, a glob a file's name may match, or a variable the command sets to one (or,
    where the gate can't fill it in, a word that starts as an option does or spells the action). What can't be filled
    in is none in a test's value (``valued``) or in a command an action runs (``running``)."""
    from scout.kb import raw_read

    if not (re.search(r"[$`]", literal) or _globs(literal) or "{" in literal):
        return False
    actions = _FD_EXEC if fd else _FIND_EXEC
    for parts in _filled_parts(literal) if re.search(r"[$`]", literal) else [[literal]]:
        if valued and not parts:
            return True  # an empty value goes, and the test takes the next word (`X=; … -name $X -name -exec rg …`)
        for k, text in enumerate(parts):
            unread = re.search(r"[$`]", text) is not None
            glued = fd and re.match(r"-[deEtSojcC]", text) is not None  # fd's `-d$N`
            if unread and not (running or glued or (valued and k == 0)):
                if text.startswith("-") or any(action in text for action in actions):
                    return True
            if unread:
                continue
            for one in raw_read.brace_expand(text) or [text]:
                if one in actions or (fd and raw_read._fd_exec_starts(one)):
                    return True
                if _globs_no_value(word, literal) and not one.startswith("-"):
                    continue  # `-name "$E"`
                if _globs(one) and (_may_be_option(one, "fd") if fd else any(_glob_may_be(one, a) for a in actions)):
                    return True
    return False


# Options whose value may be glued to them, so that nothing the shell puts after the letter makes another option:
# `awk -F[,:]`, `make -j$N`, `sed -i$EXT`.
_GLUED_VALUES = {"awk": "Fv", "make": "jlC", "sed": "i"}
_FIND_LIMITS = {"-maxdepth", "-mindepth", "-regex", "-iregex", "-fprint", "-fprint0", "-fls", "-files0-from"}
_QUOTED_BLANK = "\ue018"  # a blank that quotes kept in its word (:func:`_filled_parts`)
# `set`, a shell's name or a command word the shell fills in, and the options before another of its own.
_TAKES_OPTIONS = (
    r"(?:(?<![\w.-])(?:set|sh|bash|zsh|ksh|dash)"
    r"|(?:^|[;&|\n({`!]|\b(?:if|elif|while|until|then|do|else|exec|eval|noglob|command|builtin|env|nice|nohup|time|timeout"
    r"|sudo|xargs|stdbuf|setsid)"
    r"(?:\s+(?:-[^\s;&|]+|\d[^\s;&|]*))*\s)[^\S\n]*(?:(?:\w+=|\d*[<>])[^\s;&|]*\s+)*[\w./]*\$[^\s;&|]+)"
)
_SETS_OPTIONS = rf"{_TAKES_OPTIONS}(?:\s+[-+][^\s;&|]*(?:\s+\w+)?)*\s+"
# What may turn on NULL_GLOB or CSH_NULL_GLOB, where a glob that matches nothing goes: by name (zsh, and bash's
# `shopt -s`), zsh's `set -G` and `zsh -G`, `emulate csh`, and an option named as the command runs (`set -o $o`, not
# the `-o` of `[ "$a" -o "$b" ]` or `curl -o "$f"`). Read without quotes, backslashes and underscores, as
# _EXTENDED_GLOB is.
_NULL_GLOB = re.compile(
    rf"null-?glob|emulate\b[^;&|\n]*\bcsh|{_SETS_OPTIONS}-\w*(?-i:G)"
    r"|(?<![\w-])(?:setopt|shopt)(?![\w-])[^;&|\n]*(?:[$`*?\[]|\s[-+]\w*m)"
    rf"|(?<![\w$-])options\s*(?:\[|\+?=)|-A\s+options\b|{_SETS_OPTIONS}[-+]\w*o\s*[^\s;&|]*[$`]",
    re.I,
)
# The words given to a shell, `set` or `setopt`, or to a command word the shell fills in.
_GIVEN_OPTIONS = re.compile(rf"(?:{_TAKES_OPTIONS}|(?<![\w.-])setopt)(?![\w-])([^;&|\n]*)")


def _gives_null_glob(bare: str) -> bool:
    """Whether ``bare`` (a command as :data:`_NULL_GLOB` reads it) puts an option with a ``G`` in a variable and gives
    that to a shell, ``set`` or ``setopt`` (``g=-G; zsh $g``; not ``LDFLAGS=-lGL; make``)."""
    names = set(re.findall(r"(?<![\w-])(\w+)=-\w*G", bare))
    if not names:
        return False
    given = {name for m in _GIVEN_OPTIONS.finditer(bare) for name in re.findall(r"\$\{?[~=^]*(\w+)", m[1])}
    copies = re.findall(r"(?<![\w-])(\w+)=[^\s;&|]*?\$\{?(\w+)", bare)
    while more := {one for one, other in copies if other in names} - names:  # `h=$g; zsh $h`
        names |= more
    return bool(names & given)


# One place of a glob: any run of characters (None), or one character: (whether it is any but these, these).
_GlobPlace = tuple[bool, frozenset[str]] | None


def _globs(literal: str) -> bool:
    """Whether a word (what quotes keep literal shielded) is a glob: with EXTENDED_GLOB, ``^``, ``#`` and ``~`` too. A
    ``[`` is one only where a ``]`` closes it, or an expansion may (``[ -f x ]`` is a command)."""
    return re.search(r"[*?]|\[.*[\]$`]", literal, re.DOTALL) is not None or (
        _STATE["extended_glob"] and re.search(r"[#^]|.~", literal) is not None
    )


def _glob_places(glob: str) -> list[_GlobPlace]:
    """``glob`` as the shell reads it, not as :mod:`fnmatch` does (``[^d]`` is any character but ``d``). Letters
    match in any case (``setopt nocaseglob``). A bracket the gate doesn't read (``[[:alpha:]]``, a range across
    cases) is any character, and from an operator of EXTENDED_GLOB on (``-exe^d``, ``-exec#``) it is any text."""
    places: list[_GlobPlace] = []
    i, n = 0, len(glob)
    while i < n:
        c = glob[i]
        i += 1
        if _STATE["extended_glob"] and (c in "#^" or (c == "~" and i > 1)):
            return [*(places[:-1] if c == "#" else places), None]  # `x#` may be no `x` at all
        if c == "*":
            places.append(None)
        elif c == "?":
            places.append((True, frozenset()))
        elif c == "[":
            negated = glob[i : i + 1] in ("!", "^")
            at = i + negated
            close = glob.find("]", at + 1)
            if close < 0:
                places.append((False, frozenset(c)))  # an unclosed `[` is itself
                continue
            chars = _bracket_chars(glob[at:close])
            if chars is None:  # past a class's own `]` (`[[:alpha:]x]`), to the one that may close the bracket
                end = re.compile(r"(?:\[[:.=].*?[:.=]\]|[^\]])*\]").match(glob, at)
                places.append((True, frozenset()))
                i = end.end() if end is not None else n
                continue
            i = close + 1
            either = frozenset(x for one in chars for x in (one, one.swapcase()))
            places.append((negated, frozenset(chars) if negated else either))
        else:
            c = UNSHIELD.get(c, c)
            places.append((False, frozenset((c, c.swapcase()))))
    return places


def _bracket_chars(body: str) -> set[str] | None:
    """The characters between a glob's ``[`` and ``]``, or None for what the gate doesn't read."""
    if "[" in body or "\\" in body or any(mark in body for mark in UNSHIELD):
        return None
    chars: set[str] = set()
    for m in re.finditer(r"(.)-(.)|(.)", body, re.DOTALL):
        if m[3] is not None:
            chars.add(m[3])
        elif any(m[1] in letters and m[2] in letters for letters in (_LOWER, _UPPER, _DIGITS)):
            chars.update(map(chr, range(ord(m[1]), ord(m[2]) + 1)))
        else:
            return None
    return chars


_LOWER, _UPPER, _DIGITS = "abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "0123456789"


def _admits(place: _GlobPlace, chars: str) -> bool:
    """Whether a glob's place may be one of ``chars``."""
    return place is None or any((c in place[1]) != place[0] for c in chars)


def _glob_may_be(glob: str, text: str) -> bool:
    """Whether a file named ``text`` matches ``glob`` (:func:`_glob_places`)."""
    reached = {0}
    for place in _glob_places(glob):
        if place is None:
            reached = set(range(min(reached), len(text) + 1))
        else:
            reached = {k + 1 for k in reached if k < len(text) and _admits(place, text[k])}
        if not reached:
            return False
    return len(text) in reached


# The letters of the options that give a program code in the same word (``-cCODE``, ``-eCODE``), where they aren't
# these.
_CODE_LETTERS = {"shell": "c", "python": "cm", "node": "ep", "sed": "ef", "awk": "ef", "fd": "xX"}


def _may_be_option(literal: str, kind: str = "") -> bool:
    """Whether a file's name that ``literal`` matches may be an option of letters (``-c``, ``-ne``, ``--eval``):
    ``?c``, ``[-]c``, ``*c``, ``-[ce]``, not ``*.py`` or ``docs/*``, or an option of ``kind`` with its code glued to
    it: ``?e*)``, ``*c*)``. One that starts with a ``-`` may be whatever follows."""
    if not _globs(literal):
        return False
    places = _glob_places(literal)
    if literal.startswith("-"):
        return True
    while places:
        rest = places[1:]
        if _admits(places[0], "-") and all(_admits(place, _LOWER + _UPPER + "-") for place in rest):
            if rest or places[0] is None:
                return True
        if _admits(places[0], "-") and _glued_code(rest, _CODE_LETTERS.get(kind, "ceErp"), places[0] is None):
            return True
        if places[0] is not None:
            return False
        places = rest  # a `*` may be nothing
    return False


def _glued_code(places: list[_GlobPlace], letters: str, after_any: bool) -> bool:
    """Whether the ``places`` after a ``-`` may be option letters, one of ``letters`` and then code: text the glob
    leaves open. After a ``*`` (``after_any``) only where that text comes at once (``*c*)``), as ``*check*.py`` names a
    script."""
    for k, place in enumerate(places):
        if place is None:
            return False
        if _admits(place, letters):
            code = places[k + 1 : k + 2] if after_any else places[k + 1 :]
            if any(one is None or one[0] for one in code):
                return True
        if after_any or not _admits(place, _LOWER + _UPPER):
            return False
    return False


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
# A backslash that ends a single-quoted span (`'a\'"$v"`): literal, so it escapes nothing after the quote. Once the
# quotes are gone it would read as escaping the `$` that follows (_unsafe_expansion).
_SHIELD_BACKSLASH = "\ue007"
# EXTENDED_GLOB's `^` and `#`, quoted: marked only where a word is checked for being a glob (_mark_operators).
_QUOTED_OPERATORS = {"^": "\ue019", "#": "\ue01a"}
UNSHIELD = {
    **{v: k for k, v in _SHIELD.items()},
    **{v: k for k, v in _QUOTED_OPERATORS.items()},
    _SHIELD_DOLLAR: "$",
    _SHIELD_TICK: "`",
    _SHIELD_BACKSLASH: "\\",
}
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


def _mark_operators(text: str) -> str:
    """``text`` with each ``^`` and ``#`` that quotes or a backslash keep literal marked (:data:`_QUOTED_OPERATORS`), so
    ``sed 's/^a/b/'`` is no glob of EXTENDED_GLOB's. Those of an expansion in double quotes (``"${x#y}"``, ``"$#"``)
    stay, and so does all of a double-quoted text that runs a command."""
    out: list[str] = []
    at = 0
    for a, b in [*_quoted_spans(text), (len(text), len(text))]:
        bare, inner = text[at:a], text[a:b]
        out.append(re.sub(r"\\([#^])", lambda m: _QUOTED_OPERATORS[m[1]], bare))
        if inner[:1] == "'" or ("$(" not in inner and "`" not in inner):
            kept = r"(?!)" if inner[:1] == "'" else r"\$\{[^}]*\}|\$[#^]"
            inner = re.sub(rf"{kept}|([#^])", lambda m: _QUOTED_OPERATORS[m[1]] if m[1] else m[0], inner)
        out.append(inner)
        at = b
    return "".join(out)


def _unmark_operators(words: list[str]) -> list[str]:
    return [re.sub("[\ue019\ue01a]", lambda m: UNSHIELD[m[0]], word) for word in words]


def _shield_single(inner: str) -> str:
    """Inside single quotes everything is literal, `$` too, and a backslash at the end (_SHIELD_BACKSLASH)."""
    tail = len(inner) - len(inner.rstrip("\\"))
    body = "".join(_SHIELD.get(c, _SHIELD_DOLLAR if c == "$" else c) for c in inner[: len(inner) - tail])
    return body + _SHIELD_BACKSLASH * tail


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


def _expansion_spans(command: str) -> list[tuple[int, int]]:
    """Where the ``${…}``, ``$[…]`` and ``$((…))`` of ``command`` sit, outside single quotes: a ``#`` in one is no
    comment (``echo ${x- #}; cat …`` runs cat)."""
    if "$" not in command:
        return []
    out: list[tuple[int, int]] = []
    single = [span for span in _quoted_spans(command) if command[span[0]] == "'"]
    i = 0
    while (i := command.find("$", i)) >= 0:
        if not any(x <= i < y for x, y in single) and (skip := _expansion_end(command, i)) is not None:
            out.append((i, skip))
            i = skip
        else:
            i += 1
    return out


def _mask_arith(command: str) -> str:
    """``command`` with the operator characters (``&;|<>``) inside its arithmetic blanked: ``((…))`` the shell reads
    as arithmetic, and ``$((…))``, ``$[…]`` and ``${…}`` (:func:`_expansion_spans`). Same length."""
    spans = _expansion_spans(command)
    if "((" in command:
        masked = _mask_quoted(command)
        i = 0
        while (i := masked.find("((", i)) >= 0:
            if (i == 0 or masked[i - 1] not in "$<>") and (end := _arith_end(command, i)) is not None:
                spans.append((i, end))
                i = end
            else:
                i += 1
    if not spans:
        return command
    out = list(command)
    for a, b in spans:
        for k in range(a, b):
            if out[k] in "&;|<>":
                out[k] = " "
    return "".join(out)


def _strip_comments(command: str) -> str:
    """``command`` without its comments (:func:`_quote_scan`'s), each to the end of its line. ``cat x # it's`` is
    ``cat x``; ``a#b``, ``${#x}``, ``${x/ #a/b}``, ``$#`` and ``\\#`` keep theirs. Run after :func:`_ansi_c`."""
    if "#" not in command:
        return command
    out: list[str] = []
    at = 0
    comments = _quote_scan(command, False, _STATE["bash"])
    if comments != _quote_scan(command, False, not _STATE["bash"]):
        _STATE["differs"] = True
    ticks = _tick_spans(command) if "`" in command else []
    for i in comments[1]:
        if i < at:
            continue  # in what an earlier comment took
        out.append(command[at:i])
        at = _comment_end(command, i, ticks)  # `echo `true #`; cat …`: the comment ends at the backtick
    return "".join([*out, command[at:]])


# zsh's alternation (`(knowledge|x)-base/a.md`, core zsh even with NO_EXTENDED_GLOB) in a word's place: a group glued
# to a word, or one after a command's first word. A subshell, `$(`, `<(`, `a=(`, `((` and `f()` are not.
# `for` takes `((…;…;…))` (#911 review, round 9: `for ((i=0;i<3;i++))` was refused as a group it can't rewrite).
_RESERVED = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time", "function", "coproc", "in", "for"}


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


# zsh's `repeat N` (:func:`_zsh_repeats`), and the words after which a command may start (`then repeat …`, `! repeat
# …`, `time repeat …`). Not `in` (`for w in repeat 1 x` is a list of words) nor `function` (`function repeat` names a
# function).
_REPEAT_WORD = re.compile(r"(?<![^\s;&|(){}`])repeat(?=[ \t])")
_BEFORE_COMMAND = (_RESERVED - {"in", "function"}) | {"nocorrect", "always"}


def _at_command(masked: str, end: int, inserted: set[int]) -> bool:
    """Whether a command may start at ``end`` in ``masked`` (quoted text blanked). It fails toward yes: anywhere a
    command may start, after an operator, a line break, a `(`, a `{`, a `)` or `}` (a subshell's, a group's, an
    arithmetic command's, a case pattern's: `if (( 1 )) then`, `() { …; }`), a separator :func:`_zsh_repeats` put
    after a count (``inserted``) or a word of :data:`_BEFORE_COMMAND`. Only the shapes that surely end an argument
    say no: the `)` of a `$(…)`, `$((…))` or process substitution or of a glob glued to a word, the `}` of a
    `${…}` or a brace list, a closing backquote, and any other word (`echo repeat 1 x`, `echo $(true) repeat 1 x`)."""
    before = masked[:end].rstrip(" \t")
    if not before or len(before) in inserted:
        return True
    last = before[-1]
    if last == "`":
        return len(re.findall(r"(?<!\\)`", before)) % 2 == 1  # the backquote that opens a command
    if last == ")":
        return not _ends_argument(masked, len(before) - 1, "(", ")", "$<>=")
    if last == "}":
        return not _ends_argument(masked, len(before) - 1, "{", "}", "$")
    if last in ";&|\n({":
        return not before.endswith("${")
    return re.split(r"[\s;&|(){}`]", before)[-1] in _BEFORE_COMMAND


def _ends_argument(masked: str, k: int, opener: str, closer: str, marks: str) -> bool:
    """Whether the ``closer`` at ``k`` in ``masked`` surely ends an argument, not a command: its ``opener`` is glued
    to a word or to one of ``marks`` (`$(…)`, `<(…)`, `a=(…)`, `x(a|b)`, `${…}`), or, for a `}`, it closes a brace
    list (`{a,b}`, `{1..3}`). A `)` inside a substitution that ends a case pattern (`$(case x in x) …`) doesn't, and
    when the gate can't tell (`(case x in x) …`: a subshell's `(` or the pattern's), it doesn't either. Nor does an
    empty `()`, a function definition's (`f() repeat 1 sh`)."""
    depth, j = 0, k - 1
    while j >= 0:
        if masked[j] == closer:
            depth += 1
        elif masked[j] == opener:
            if depth == 0:
                break
            depth -= 1
        j -= 1
    if j < 0:
        return False  # a case pattern's `x)`, or a closer the gate can't pair
    inner = masked[j + 1 : k]
    if opener == "(" and not inner.strip():
        return False  # `f()`, `f ()`: a function definition, whose body follows (zsh defines one even in `echo x()`)
    if len(re.findall(r"(?<![\w-])case(?![\w-])", inner)) > len(re.findall(r"(?<![\w-])esac(?![\w-])", inner)):
        return False  # `$(case x in x) …`: the pattern's `)`, inside the substitution
    glued = j > 0 and (masked[j - 1] in marks or masked[j - 1].isalnum() or masked[j - 1] in "_./~*?-")
    if glued:
        return True
    return opener == "{" and re.fullmatch(r"[^\s;&|(){}`]*(?:,|\.\.)[^\s;&|(){}`]*", inner) is not None


def _zsh_repeats(command: str) -> str:
    """``command`` with each zsh ``repeat N`` followed by a separator: ``repeat N do sh; done`` is read as ``repeat
    N; do sh; done``, ``repeat N { sh; }`` as ``repeat N; { sh; }`` and ``repeat N sh`` as ``repeat N; sh`` (all
    the same to zsh, whose parser skips separators after the count). The body's first command is then a segment of
    its own, a loop body's like ``while true; do sh``'s, so it reads what is piped into the loop (``printf 'cat x' |
    repeat 1 do sh; done`` runs ``cat x``). The count stays where it is, judged as before."""
    if "repeat" not in command:
        return command
    masked = _mask_quoted(command)
    out: list[str] = []
    at = 0
    inserted: set[int] = set()  # where a `;` went after a count (`repeat 1 repeat 2 x`: the second is a body's)
    for m in _REPEAT_WORD.finditer(masked):
        if m.start() < at:
            continue  # inside a count already passed
        if not _at_command(masked, m.start(), inserted):
            continue  # an argument (`echo repeat 1 x`, `for w in repeat 1 x`, `echo $(true) repeat 1 x`)
        i = m.end()
        while i < len(masked) and masked[i] in " \t":
            i += 1
        start = i
        while i < len(masked) and masked[i] not in " \t\n;&|<>)":  # the count: one word, `$((n))` and `${n}` whole
            if masked.startswith(("$(", "${"), i):
                i = _closing(masked, i + 1)
            elif masked[i] == "`":
                close = masked.find("`", i + 1)
                i = len(masked) if close < 0 else close + 1
            elif masked[i] == "\\":
                i += 2
            else:
                i += 1
        i = min(i, len(masked))
        rest = masked[i:].lstrip(" \t")
        if i == start or not rest or rest[0] in ";&|<>)\n":
            continue  # no count, or a separator (or the end) after it already
        out += [command[at:i], ";"]
        at = i
        inserted.add(i)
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
    # An escaped character masked too (review of #1036, round 15): `\(` is a literal paren (`find . \( -name a \)`),
    # and `\|`, `\;` or `\)` before a group is an argument's text, never a separator.
    masked = re.sub(r"\\.", "\0\0", _mask_quoted(command), flags=re.S)
    out: list[str] = []
    at = 0
    rewritten: list[int] = []  # where each group's rewrite ends in the result
    flagged: dict[int, str] = {}  # the parameter's flags that ended there
    for m in re.finditer(r"\(", masked):
        i = m.start()
        if i < at:
            continue
        before = masked[:i]
        # Glued to a word (`kn(o|)w`, `${x}(…)`, `{,}(…)`, `(a|b)(c|d)`); only `$(`, `<(`, `>(`, `((`, `=(` starting
        # a word and an opening backquote's `(` aren't. A closing backquote's is a qualifier on the word it ends
        # (`echo \`echo a\`(e:…:)`), and so is a mid-word `=(` (review of #1036, round 16).
        prev = before[-1:]
        glued = (bool(out) and i == at) or (
            bool(before)
            and (
                prev not in " \t\n;&|(<>=$`"
                or (prev == "=" and not _equals_starts_word(masked, i - 1) and not _array_assignment(before))
                or (prev == "`" and before.count("`") % 2 == 0)
            )
        )
        if not glued:
            word = before.rstrip(" \t")
            if not word or len(word) == len(before) or word[-1] in "\n;&|({`)" or _reserved_before(word):
                # Command position: a subshell (`x; (cd y)`, `then (cd x; ls)`), `((`, or `{ …; } (…)`. Its `)`
                # must end a word: one glued to more (`then (docs)(P:--pre=bash:)` in argument position, misread)
                # fails closed.
                end = _closing(masked, i)
                substitution = before[-1:] in ("$", "<", ">", "=", "`")  # `$(…)x`, `<(…)`: a word goes on after one
                if not substitution and masked[end : end + 1] not in ("", *" \t\n;&|)<>}"):
                    _STATE["unparsed"] = True
                    return command
                continue
            # anything else is an argument, a redirect's target too (`cat < (kn*|x)-base/a.md`)
        close = masked.find(")", i + 1)
        if not glued and close > 0 and _opens_word_list(before) and not re.search(r"[(|]", masked[i + 1 : close]):
            # A short-form loop's word list (`foreach x (a b) cmd; end`, `for i (1 2) cmd`): its words as `in`'s,
            # and a line break where the list ends, so the command after it is a command of its own. Its `)` must
            # end a word (`for f (docs)(P:--pre=bash:) …` fails closed).
            if masked[close + 1 : close + 2] not in ("", *" \t\n;&|"):
                _STATE["unparsed"] = True
                return command
            out += [command[at:i], "in ", command[i + 1 : close], "\n"]
            at = close + 1
            continue
        # KSH_GLOB's (or bash's extglob) `@(a|b)`, `!(x)`, `*(x)`.
        ksh = glued and before[-1:] in _KSH_OPERATORS and _glob_options()
        # Never qualifiers: a parameter's flags (`${(e)v}`, which the eval-sink rules judge). A ksh group with no
        # `|` may still be one: zsh reads a trailing `?(e:cmd:)`, `@(…)`, `+(…)` as qualifiers even under KSH_GLOB,
        # and a `setopt` never changes how its own line parses (review of #1036, round 18).
        flags = before.endswith("${")
        inner = command[i + 1 : close] if close > 0 else ""
        if (
            close < 0
            or "(" in masked[i + 1 : close]
            or "\0" in masked[i + 1 : close]
            or re.search(r"[$`\\]", inner)
            or (glued and not flags and _qualifier_runs_code(inner))
        ):
            _STATE["unparsed"] = True
            return command
        if not inner:
            continue  # `f()`: a function, not a glob
        alts = inner.split("|")
        if ksh:
            # KSH_GLOB's (or bash's extglob) `@(a|b)`, `!(x)`, `+(x)`, `*(x)`, `?(x)`: the gate doesn't model them,
            # so the group is also any name (`*`), beside what it spells with the operator as a character.
            out += [command[at : i - 1], "{" + ",".join([*(before[-1] + a for a in alts), "*"]) + "}"]
        else:
            out += [command[at:i], ("{" + ",".join(alts) + "}") if len(alts) > 1 else inner]
        at = close + 1
        rewritten.append(sum(map(len, out)))
        if flags:
            flagged[rewritten[-1]] = inner
    result = "".join([*out, command[at:]])
    _mark_paren_words(result, rewritten, flagged)
    return result


# A parameter's flags that quote or sort its value or change its case (`${(q)p}`, `${(L)p}`), so each word it gives is
# one that `$p`, split at its blanks, may give.
_PLAIN_FLAGS = re.compile(r"(?:q[-+]?|[@oOnuiaLUC])+")
# And those that also take quotes out, or split or join at a separator, a line break or a character that no name holds
# (`${(z)FLAGS}`, `${(Q)p}`, `${(s:,:)p}`): so does each word, unless a `-` in the value may come to start one.
_SPLIT_FLAGS = re.compile(r"(?:q[-+]?|[zf@oOnuiaLUCQ]|[js]([^\w\s./-])[^\w\s./-]+\1)+")
_MAY_START_OPTION = re.compile(r"(?<![\w./])-")
# An expansion that cuts or replaces text by a pattern, whose glob is none of the word's (`${p%.*}`).
_EDITED = re.compile(r"\$\{\w+[%#/][^{}]*\}")


def _without_flags(word: str, literal: str, finds: bool) -> str | None:
    """``literal`` with the flags the rewrite left in it taken out (``${(q)p}``, rewritten to ``${qp}``, is ``${p}``),
    where that is all the rewrite did in ``word`` and they are :data:`_PLAIN_FLAGS` (or :data:`_SPLIT_FLAGS`, where no
    known value may give an option), else None. None too where the word holds any other ``${…}`` than a plain
    ``${NAME}``: an operator or a modifier may edit the value. ``finds``: for ``find`` or ``fd``, whose options' case
    counts (``E=-EXEC; find … ${(L)E}``)."""
    if word in _STATE["group_words"] or word not in _STATE["flag_words"]:
        return None
    if "$" not in literal:
        literal = word  # a runner's command, judged again with each of its words quoted (`timeout 5 make ${(z)F}`)
    plain = True
    for flags, name in _STATE["flag_words"][word]:
        if not _SPLIT_FLAGS.fullmatch(flags) or "${" + flags + name in _STATE["command"]:  # `${qp}` itself
            return None
        plain = plain and _PLAIN_FLAGS.fullmatch(flags) is not None and not (finds and re.search("[LUC]", flags))
        literal = literal.replace("${" + flags + name + "}", "${" + name + "}")
    if "${" in re.sub(r"\$\{\w+\}", "", literal):
        return None
    if not plain and any(_MAY_START_OPTION.search(" ".join(parts)) for parts in _filled_parts(literal)):
        return None
    return literal


def _mark_paren_words(text: str, ends: list[int], flagged: dict[int, str]) -> None:
    """Note each word of ``text`` that a glob group or qualifier was rewritten in (the group ending at each of
    ``ends``), as the walk's words spell it (quotes taken out) and each word its brace list makes, so the checks of
    a search's or pager's arguments refuse it (:func:`_unfollowed_word`): a zsh qualifier adds or rewrites words
    (``docs/a.md(P:--pre=bash:)``, ``(:t:s/a.md/--pre=bash/)``, ``(+f)``), and the rewrite drops its parentheses
    (review of #1036, round 14). ``flagged``: the ends of a parameter's flags (:func:`_without_flags`)."""
    from scout.kb import raw_read

    masked = _mask_quoted(text)
    for at in ends:
        start = end = at
        while start > 0 and masked[start - 1] not in _WORD_ENDS:
            start -= 1
        while end < len(masked) and masked[end] not in _WORD_ENDS:
            end += 1
        if masked[start - 1 : start] in ("(", ")") or masked[end : end + 1] == "(":
            # glued to a paren the rewrite left (a group it read as a subshell's): the word is longer than this
            _STATE["unparsed"] = True
            return
        word = raw_read._unquoted(text[start:end])
        marked = [word, *(raw_read.brace_expand(word) or [])]
        _STATE["paren_words"].update(marked)
        if at in flagged:
            named = re.match(r"\w*", text[at:])
            for one in marked:
                _STATE["flag_words"].setdefault(one, set()).add((flagged[at], named[0] if named else ""))
        else:
            _STATE["group_words"].update(marked)


def _reserved_before(word: str) -> bool:
    """Whether ``word`` (masked text before a `(`, blanks after it stripped) ends with a reserved word in command
    position, after which a `(` opens a subshell: one at the start, after a separator or after another such word
    (`then (cd x)`, `! time (cd x)`), never after an argument (`rg x then (docs)`); `in` only after `case WORD`
    (a pattern's optional `(`). Or with a group's closing `}` (`{ …; } (…)`)."""
    last = re.split(r"[\s;&|(){}]", word)[-1]
    prev = word[: len(word) - len(last)].rstrip(" \t")
    if last == "" and word.endswith("}"):
        return True
    if last == "in":
        return re.search(r"(?:^|[\s;&|(){}])case\s+[^\s;&|(){}]+$", prev) is not None
    if last not in _RESERVED:
        return False
    return not prev or prev[-1] in "\n;&|({)}`" or _reserved_before(prev)


# What ends a word for :func:`_mark_paren_words`.
_WORD_ENDS = frozenset(" \t\n;&|<>()`")


# zsh's brace groups need no blank around their braces when IGNORE_BRACES and IGNORE_CLOSE_BRACES are unset, as in a
# run's shell (checked in /bin/zsh 5.9): a `{` that starts a word where a command may start opens a group however
# the word goes on (`{cat x}`, `{bash} <<< …`), and a `}` that closes no brace its own word opened closes a group
# when one of these, or the end, follows it (`x}` and a lone `}` alike; `a}b` and `x}}`'s first are plain text). The
# backquote that ends a backquoted command ends its text too (`` x=`{cat a}` ``).
_CLOSES_AFTER = frozenset(" \t\n;&|<>)")
# The words a command may follow (`repeat N`'s count too, below): a glued `{` after one opens a group.
_STARTS_COMMANDS = frozenset(
    {"{", "!", "if", "then", "elif", "else", "do", "while", "until", "time", "coproc", "always"}
)
# A brace list as a whole command word (`{echo,hi}`, `{1..3}`): bash expands it, so it is left to the brace readers.
_LIST_WORD = re.compile(r"\{[^{}\s;&|<>()`\\]*(?:,|\.\.)[^{}\s;&|<>()`\\]*\}")


# The most here-strings, here-documents and process substitutions one compound command is fed (:func:`_group_feeds`):
# past it the walk of the text a shell in it would run grows too slow for the gate's watchdog, and a run's read is
# denied unchecked.
MAX_GROUP_INPUTS = 32
# An input redirect from a process substitution (`< <(…)`, `<> <(…)`, `< =(…)`, zsh's `<<(…)`): what
# :func:`_group_feeds` looks for besides `<<`, and what a segment's code reads (:func:`_segment_input`).
_STDIN_PROCSUB = re.compile(r"<>?\s*[<=]\(")
# The words a compound command opens with, and the word that closes each kind (zsh's short forms, `for i (1) { … }`,
# close with their group's `}`: their group is fed as a group).
_LOOP_OPENERS = frozenset({"while", "until", "for", "select", "repeat"})
_COMMAND_AFTER = frozenset({"{", "}", "!", "if", "then", "elif", "else", "do", "while", "until", "time", "coproc"})
# An echo or printf whose output the pipe rules read (as _stdin_for_reads does), after any keywords before it.
_PLAIN_PRINTER = re.compile(
    r"((?:\s*(?:then|do|else|elif|if|while|until|time|!)(?=\s))*)(\s*(?:echo|printf)\s.*)", re.S
)


# What :func:`zsh_ended_tests` reads: in commands (a test's `[[` and `]]` are bare words there, and a `case` pattern's
# `)` closes nothing), in an unquoted `${…}`, in a `"…"` string, and in a `${…}` inside one.
_STRINGS = r"\\.|\$'(?:\\.|[^'\\])*'|'[^']*'"
_IN_COMMANDS = re.compile(
    rf"{_STRINGS}|\"|\$\{{|\$?\(|[)`]|(?<![^\s;&|(])#[^\n]*"
    r"|(?<![^\s;&|()])\]\](?=[\s;&|)}>]|<(?!\d*-\d*>)|$)|(?<![^\s;&|(){}<>`])(?:\[\[(?=[\s(])|esac(?![^\s;&|()`])"
    r"|case\s+(?:\"[^\"]*\"|'[^']*'|[^\s\"';&|])+\s+in(?=\s))",
    re.S,
)
_IN_BRACES = re.compile(rf"{_STRINGS}|\"|\$\{{|\$\(|[`}}]", re.S)
_IN_QUOTES = re.compile(r"\\.|\"|\$\{|\$\(|`", re.S)
_IN_QUOTED_BRACES = re.compile(r"\\.|\"|\$\{|\$\(|[`}]", re.S)
_READ_IN = {"${": _IN_BRACES, '"': _IN_QUOTES, '"${': _IN_QUOTED_BRACES}
_TEST_OPENS = re.compile(r"\[\[[\s(]")
_REDIRECT_AT = re.compile(rf"{REDIRECT_FD}?(?:{REDIRECT_OPS})")
# The redirects a test takes after its `]]` (`[[ -n x ]] 2>/dev/null cmd`: zsh gives them to the test), up to one
# whose target this can't read. A process substitution is read when its commands are plain words (`2> >(cat)`).
_PLAIN_BRACED = r"\$\{[^{}\"'\\`]*\}"
_TEST_REDIRECTS = re.compile(
    rf"(?:[ \t]*{_REDIRECT_AT.pattern}[ \t]*(?:{_STRINGS}|{_PLAIN_BRACED}|[<>]\((?![^()]*case)[\w\s./|>&-]*\)"
    rf"|\"(?:\\.|{_PLAIN_BRACED}|\$(?![({{])|[^\"$\\`])*\"|\$(?![({{'\"])|[^\s;&|()<>`\"'\\$])+)*[ \t]*",
    re.S,
)
_CONTINUED = re.compile(r"(?<!\\)((?:\\\\)*)\\\n")  # a line's end that a backslash takes out


def zsh_ended_tests(command: str) -> tuple[str, bool]:
    """``command`` with a separator after each ``[[ … ]]`` test that a command follows with none, and whether a
    test's end is in doubt. zsh runs ``if [[ -n x ]] cat f``, ``while [[ … ]] { cmd }`` and ``elif [[ … ]] then cmd``
    (bash the last too), where a reader that splits at separators takes the segment's one command for ``[[``.

    Quotes are read as the shell nests them (``"$(echo "it's")"``), and each here-document's body on its own. A quoted
    ``"]]"``, one glued to its word (``[[:alpha:]]``, ``${x}]]``, a pattern's ``(a)]]`` but not a group's ``(-n x)]]``)
    and one no test is open for (``echo ]] b``) end no test. In doubt: a ``]]`` with a command after it inside
    parentheses the test opened (zsh reads ``(a ]] b)`` as one pattern) or where a command would start, a redirect
    after it that can't be read, backquotes nested in backquotes, and any ``[[`` left without its ``]]``.

    A line continued at a test's edge is read as the shell reads it, without the backslash and the newline; the text
    that comes back keeps them, and the separator goes after one that follows the test."""
    if "[[" not in command.replace("\\\n", ""):
        return command, False
    outer, bodies = command, []
    docs = _heredocs(command, even_dollars_escape=False) if "<<" in command else []
    for _at, _end, _expands, body, body_end, after in docs:
        if body >= 0:
            bodies.append((body, command[body:body_end]))
            outer = outer[:body] + "\n" * (after - body) + outer[after:]
    ends, doubt = _test_ends(outer)
    for at, text in bodies:
        more, unsure = _test_ends(text)
        ends += [at + end for end in more]
        doubt = doubt or unsure
    out, kept = [], 0
    for end in sorted(ends):
        out += [command[kept:end], ";"]
        kept = end
    return "".join([*out, command[kept:]]), doubt


def _back(text: str, at: int, blanks: str) -> int:
    """Where the last character before ``at`` that is none of ``blanks`` ends."""
    while at and text[at - 1] in blanks:
        at -= 1
    return at


def _opens_group(text: str, outer: tuple[str, int], at: int) -> bool:
    """Whether the ``(`` at ``at`` groups conditions of the test or group ``outer`` (``[[ (-n x)]]``, ``! (…)``,
    ``a && (…)``): any other is part of a pattern (``x == (a|b)``)."""
    before = _back(text, at, " \t\n")
    last = text[max(0, before - 2) : before]
    return outer == ("[[", before - 2) or last in ("&&", "||") or last[-1:] == "(" or (last[-1:] == "!" and before < at)


def _test_ends(text: str) -> tuple[list[int], bool]:
    """Where :func:`zsh_ended_tests` puts a separator in ``text`` (which holds no here-document), and its doubt."""
    # Read without its continued line ends: where each was taken out, to place a test's end in ``text`` as written.
    cuts = [m.end() - 2 * i for i, m in enumerate(_CONTINUED.finditer(text), 1)]
    text = _CONTINUED.sub(r"\1", text) if cuts else text
    restored = 0  # how many characters went back in, all before what is still to be read
    ends: list[int] = []
    doubt = False
    nest: list[tuple[str, int]] = []  # what is open, innermost last, and where it opened ("[[(": a test's group)
    tests = ticks = 0  # how many `[[` and backquotes are open
    quoted_ticks = False  # the backquotes are in a string: the shell takes the backslash off `\"` before it reads them
    at = 0
    glued = ended = -1  # the end of the last token that its word may go on from, and of the last test's redirects
    while m := _READ_IN.get(nest[-1][0] if nest else "", _IN_COMMANDS).search(text, at):
        token, at = m[0], m.end()
        top = nest[-1][0] if nest else ""
        if ticks and (token == "\\`" or (quoted_ticks and token == "\\\\" and text[at : at + 1] in ("\\", '"', "'"))):
            doubt = True  # backquotes in backquotes, or a quote escaped twice
        if token[0] == "#" and m.start() != glued:
            i = bisect_right(cuts, m.start() - restored)
            if i < len(cuts) and cuts[i] + restored <= at:
                # A comment ends at its line's end, a backslash before it or not: that one goes back in.
                at = cuts.pop(i) + restored
                text = f"{text[:at]}\\\n{text[at:]}"
                at += 1
                restored += 2
        if quoted_ticks and token == '\\"':
            token = '"'
        if m.start() == glued and token[0] in "]#":
            at = m.start() + 1  # `x\ ]]`, `a\ #b`, `(a)]]`: the word goes on
        elif token[0] in "\\'" or token[:2] == "$'":
            glued = at
        elif token == "`" and ticks:
            while (closed := nest.pop()[0]) != "`":
                tests -= closed == "[["
                doubt = doubt or closed == "[["
            ticks, quoted_ticks, glued = 0, False, at
        elif token == top == '"' or token == "}" or (token == ")" and top in ("(", "[[(")):
            nest.pop()
            glued = -1 if top == "[[(" else at
        elif (token, top) == ("esac", "case"):
            nest.pop()
        elif token == "(" and top in ("[[", "[[(") and _opens_group(text, nest[-1], m.start()):
            nest.append(("[[(", m.start()))
        elif token in ('"', "`", "(", "$(", "[["):
            nest.append((token.lstrip("$"), m.start()))
            quoted_ticks = quoted_ticks or (token == "`" and top[:1] == '"')
            ticks += token == "`"
            tests += token == "[["
        elif token == "${":
            nest.append(('"${' if top[:1] == '"' else "${", m.start()))
        elif token[:4] == "case":
            nest.append(("case", m.start()))
        elif token == "]]" and tests:
            if top == "[[":
                nest.pop()
                tests -= 1
            redirects = _TEST_REDIRECTS.match(text, at)
            end = ended = redirects.end() if redirects else at
            unread = _REDIRECT_AT.match(text, end) is not None
            if not unread and (end == len(text) or text[end] in ";&|)\n"):
                continue  # a separator (or the end) after it already
            cut = bool(text[at:end].strip()) and text[end - 1] not in " \t"  # a target that goes on (`>$(…)`)
            doubt = doubt or unread or cut or top != "[["
            ends.append(end + 2 * bisect_right(cuts, end - restored))
        elif token == "]]":  # no test is open: where a command would start, the last one may have ended too early
            before = _back(text, m.start(), " \t")
            doubt = doubt or m.start() == ended or before == 0 or text[before - 1] in ";&|\n("
    # Left open: a test, or what may have hidden one.
    left = next((start for kind, start in nest if kind not in ("(", "[[(")), None)
    return ends, doubt or tests > 0 or (left is not None and _TEST_OPENS.search(text, left) is not None)


def _redirect_amp(masked: str, i: int) -> bool:
    """Whether the ``&`` at ``i`` is a redirect's (``2>&1``, ``&>f``, ``<&3``), not a separator."""
    return masked[i - 1 : i] in ("<", ">") or masked[i + 1 : i + 2] == ">"


def _compound_openers(masked: str) -> dict[int, int]:
    """Where each ``if``/``case``/loop that a ``fi``/``esac``/``done`` closes opens (zsh's ``foreach`` closed by its
    ``end`` too), by the closing word's end, in
    ``masked`` (quotes masked); -1 for a closing word that closes nothing the reading found open. A word counts
    where a command may start: after a separator or one of :data:`_COMMAND_AFTER`, but for a case pattern's
    (``(fi)``, ``;; done|x)``, ``in esac)``). A closer pairs with the nearest open word of its kind (a ``done`` with a
    loop that has had its ``do``, `repeat N do`'s too); a short form left open between them (`for i (1) { …; }`,
    which has no ``done``) is passed over. Past :data:`MAX_GROUP_INPUTS` times 8 words open at once the walk fails
    closed."""
    out: dict[int, int] = {}
    stack: list[list[Any]] = []  # each open word, where it starts, and (a loop) whether its `do` came
    previous, previous_end = "", 0
    count = 0  # 1: this word is `repeat`'s count; 2: the word after it (`repeat 3 do …`)
    subject = 0  # 1: this word is `case`'s subject; 2: the word after it, the header's `in` if it is one
    header = alternative = False  # the previous word ended a `case WORD in` header; it was a pattern
    naming = 0  # 1: this word is a for/foreach/select loop's name, which a short-form `(…)` list may follow
    listed_to = -1  # where a short-form loop's word list ends (`foreach x (fi end) …`): its words are no keywords
    for m in re.finditer(r"[^\s;&|()<>`\0]+", masked):
        word = m[0]
        between = masked[previous_end : m.start()]
        commands = previous_end == 0 or any(c in ";&|\n()`" for c in between)
        listed = m.start() < listed_to
        if naming and word not in ("in", "do"):
            rest = masked[m.end() : m.end() + 200].lstrip(" \t")
            if rest[:1] == "(":  # the list: `foreach x (a b)`
                close = masked.find(")", m.end())
                listed_to = len(masked) if close < 0 else close
            naming = 1 if rest[:1] not in ("(", ";", "&", "|", "\n", "") else 0  # `for a b (…)`: more names
        else:
            naming = 0
        stage, count = count, 2 if count == 1 else 0
        heading, subject = subject, 2 if subject == 1 else 0
        pattern = masked[m.end() : m.end() + 1] in (")", "|") and (
            masked[m.start() - 1 : m.start()] == "("  # `(fi)`; `;; esac)` is the case's end
            or (alternative and between.strip(" \t\n") == "|")  # `a|done)`
            or (
                word != "esac"
                and ((header and not any(c in ";&|" for c in between)) or re.search(r";[;&|]", between) is not None)
            )
        )
        header, alternative = heading == 2 and word == "in", pattern
        if pattern or listed:
            pass  # a case pattern (`(fi) …;;`), a short-form loop's list (`foreach x (end) …`)
        elif commands or previous in _COMMAND_AFTER or (word == "do" and stage == 2):
            if word in ("if", "case", "foreach") or word in _LOOP_OPENERS:
                if len(stack) >= MAX_GROUP_INPUTS * 8:
                    _STATE["unparsed"] = True
                    return out
                stack.append([word, m.start(), False])
                count = 1 if word == "repeat" else count
                subject = 1 if word == "case" else subject
                naming = 1 if word in ("for", "foreach", "select") else naming
            elif word == "do":
                loop = next((e for e in reversed(stack) if e[0] in _LOOP_OPENERS and not e[2]), None)
                if loop is not None:
                    loop[2] = True
            elif word in ("fi", "esac", "done", "end"):
                at = next(
                    (
                        j
                        for j in range(len(stack) - 1, -1, -1)
                        if stack[j][0] == {"fi": "if", "esac": "case", "end": "foreach"}.get(word)
                        or (word == "done" and stack[j][2])
                    ),
                    None,
                )
                out[m.end()] = -1 if at is None else stack[at][1]
                if at is not None:
                    del stack[at:]
        previous, previous_end = word, m.end()
    return out


def _group_feeds(command: str) -> str:
    """``command`` with the here-strings, here-documents and process substitutions each compound command takes on
    its stdin also piped into it: a
    ``{ …; }`` or ``( … )`` group, an ``if``/``case``/loop (``if …; fi <<< x``), and what zsh runs as one
    (``repeat N { …; }``, ``{ …; } always { …; }``, a group a case pattern runs, an anonymous function and its
    arguments). ``{ bash; } <<< 'cat x'`` is read as ``printf '%s\\n' 'cat x' | { bash; } <<< 'cat x'``,
    ``( sh ) <<__scout_hd_0__`` as ``cat <<__scout_hd_0__ | ( sh ) <<__scout_hd_0__``, so each command in it reads
    the text as a pipeline's member does (the piped-shell rules): the shell hands a compound command's input to
    every command in it. Several inputs are one ``printf`` of them all. One that is itself piped into reads the pipe
    and then its inputs as one stream (zsh's MULTIOS): an ``echo`` or ``printf`` piped in becomes one ``printf`` of
    that stream, its text glued to the first input as zsh glues it (``printf 'cat x' | { sh; } <<< '.md'`` runs
    ``cat x.md``). Anything else piped in, and a closing word the reading can't pair, fail closed (the walk's
    TOO_MANY), as do more than :data:`MAX_GROUP_INPUTS` inputs. The walk calls this once :func:`_split_heredocs`
    has made each here-document a mark (``<<__scout_hd_N__``) whose body is in the walk's state. A named
    function's body (``f() { …; } <<< x``) is left alone: each call is fed (:func:`_segment_input`).

    A process substitution on stdin (``< <(…)``, ``< =(…)``, zsh's ``<<(…)``, ``0< <(…)``) feeds the command what
    it prints: ``while true; do sh; break; done < <(printf 'cat x')`` is read as ``printf 'cat x' | while …; done
    < <(printf 'cat x')``, as ``sh < <(…)`` is (the piped-shell rules judge the writer). Several commands in it, or
    several inputs (zsh's MULTIOS reads them all, in their order), are one ``{ …; }`` group writing them, which the
    pipe rules can't read: a shell given it is refused. One that is piped into as well fails closed. Linear in the
    text."""
    if "<<" not in command and _STDIN_PROCSUB.search(command) is None:
        return command
    masked = _mask_quoted(command)
    pairs: dict[int, int] = {}  # each closing brace or parenthesis -> its opening one
    stack: list[int] = []
    for i, c in enumerate(masked):
        if c in "{(" and not _escaped(masked, i):
            stack.append(i)
        elif c in "})" and not _escaped(masked, i) and stack and masked[stack[-1]] == "{("[c == ")"]:
            pairs[i] = stack.pop()
    closes = {o: c for c, o in pairs.items()}  # each opening parenthesis -> its closing one
    compounds = _compound_openers(masked)
    redirects = list(_REDIRECT.finditer(masked))
    starts: dict[int, int] = {}  # each redirect's end (its trailing blanks off) -> its start
    for m in redirects:
        e = m.end()
        while e > m.start() and masked[e - 1] in " \t":
            e -= 1
        starts[e] = m.start()
    passed: dict[int, int] = {}  # each redirect's start -> where the command before it and its other redirects ends

    def back(k: int) -> int:
        while k and masked[k - 1] in " \t":
            k -= 1
        return k

    def word_before(k: int, word: str) -> int | None:
        """Where ``word`` starts if it is the whole word ending at ``k``."""
        a = k - len(word)
        if a >= 0 and masked[a:k] == word and (a == 0 or masked[a - 1] in " \t\n;&|(){}`"):
            return a
        return None

    def function_at(k: int) -> tuple[int, bool] | None:
        """Where a ``function`` header ending at ``k`` starts, and whether it is an anonymous function's: no name,
        only options (``function -T { …; }``)."""
        m = re.search(r"(?:^|[\s;&|(){}`])function((?:[ \t]+[^\s;&|()<>{}`]+)*)$", masked[max(0, k - 200) : k])
        if m is None:
            return None
        return k - len(m[0]) + m[0].index("function"), all(w.startswith("-") for w in m[1].split())

    def opened(o: int) -> tuple[list[int], bool]:
        """Where the compound command whose group opens at ``o`` starts (two places for ``always``'s), and whether
        it is an anonymous function's (which may take arguments); none for a named function's body or no group."""
        j = back(o)
        if masked[o] == "{" and (masked[o - 1 : o] == "$" or masked[o + 1 : o + 2] not in (" ", "\t", "\n")):
            return [], False  # `${x}`, `{x}>f`: no group
        if masked[o] == "(" and (masked[o - 1 : o] in ("$", "<", ">", "=", "(") or masked[o + 1 : o + 2] == "("):
            return [], False  # a substitution or arithmetic
        if j == o and o and masked[o - 1] not in ";&|\n(){}`!":
            return [], False  # `a{ …`, a word's own parentheses
        if masked[j - 1 : j] == ")":
            p = pairs.get(j - 1)
            if p is not None and not masked[p + 1 : j - 1].strip(" \t"):
                named = back(p)
                header = function_at(named)
                if header is not None:
                    return ([header[0]], True) if header[1] else ([], False)  # `function -T () { …; }`
                if named and masked[named - 1] not in ";&|\n(){}`":
                    return [], False  # `f() { …; }`: a function's body
                return [p], True  # an anonymous function, run where it is defined: `() { …; } <<< x`
            return [o], False  # a case pattern's `)`, `for i (1)`'s list
        header = function_at(j)
        if header is not None:
            return ([header[0]], True) if header[1] else ([], False)  # `function { …; }`; `function f { …; }`
        window = masked[max(0, j - 200) : j]
        m = re.search(r"(?:^|[\s;&|(){}`])(repeat\s+\S+)$", window)
        if m:
            return [j - len(window) + m.start(1)], False  # `repeat 3 { …; }`: from `repeat`
        always = word_before(j, "always")
        if always is not None:
            k = back(always)
            if masked[k - 1 : k] == "}" and k - 1 in pairs:
                return [pairs[k - 1], o], False  # `{ …; } always { …; }`: both run on the input
        return [o], False

    # Each compound command's start -> where to feed it, and its inputs in order: ("text", a here-string's word or
    # `<<` and a here-document's mark), ("sub", a process substitution's command).
    feeds: dict[int, tuple[list[int], list[tuple[str, str]]]] = {}
    for m in redirects:
        k = back(m.start())
        while True:  # back over the command's other redirects (`{ sh; } 2>/dev/null <<< x`), each passed already,
            if k in starts:
                k = passed[starts[k]]
                break
            o = pairs.get(k - 1) if masked[k - 1 : k] == ")" else None
            if o is None or masked[o - 1 : o] not in ("<", ">"):
                break
            k = back(o - 1)  # and a redirect's process substitution (`> >(cat -u)`), whose word ends at its blank
        passed[m.start()] = k
        cut = re.match(r"[^;&()`]*", masked[m.start(2) : m.end(2)])  # the word ends at a separator (`<<< x; …`)
        word = command[m.start(2) : m.start(2) + (len(cut[0]) if cut else 0)]
        sub = _stdin_procsub(m, masked, closes)
        if sub is not None:
            given = ("sub", command[sub[0] + 1 : sub[1]])
        elif (m[1] == "<<<" and word) or (m[1] in ("<<", "<<-") and _HD_MARK.fullmatch(word)):
            given = ("text", word if m[1] == "<<<" else "<<" + word)
        else:
            continue
        points: list[int] = []
        if masked[k - 1 : k] in ("}", ")") and k - 1 in pairs:
            points = opened(pairs[k - 1])[0]
        elif compounds.get(k, 0) == -1:
            _STATE["unparsed"] = True  # a closing word read as closing nothing: a case pattern, or a misread
            continue
        elif k in compounds:
            points = [compounds[k]]  # `if …; fi`, `… done`, `case … esac`
        else:
            a = k  # an anonymous function's arguments (`() { sh; } a b <<< x`)
            while a and masked[a - 1] not in ";&|\n(){}`<>":
                a -= 1
            if masked[a - 1 : a] == "}" and a - 1 in pairs:
                found, anonymous = opened(pairs[a - 1])
                points = found if anonymous else []
        if points and sub is not None and _UNREAD_WRITER.search(masked[sub[0] + 1 : sub[1]]):
            _STATE["unparsed"] = True  # a comment or a case pattern may hold its `)`: what zsh runs is unread
            continue
        if points:
            feeds.setdefault(points[0], (points, []))[1].append(given)
    edits: list[tuple[int, int, str]] = []
    bodies: list[tuple[str, bool]] = _STATE["bodies"]
    for first, (points, fed_in) in feeds.items():
        if len(fed_in) > MAX_GROUP_INPUTS:
            _STATE["unparsed"] = True  # fail closed (_run_escape's TOO_MANY), and fast
            continue
        inputs = [text for kind, text in fed_in if kind == "text"]
        texts: list[str] = []  # each input as shell words that give its text, without the here-string's newline
        writers: list[str] = []  # each input as a command that prints it, in their order
        for kind, text in fed_in:
            mark = _HD_MARK.fullmatch(text[2:]) if kind == "text" and text.startswith("<<") else None
            if kind == "sub":
                writers.append(text)
                continue
            if mark is None:
                texts.append(text)
            elif int(mark[1]) < len(bodies):
                body, expands = bodies[int(mark[1])]
                texts.append(_arg_text(body.removesuffix("\n")) if expands else shlex.quote(body.removesuffix("\n")))
            else:
                continue
            writers.append("printf '%s\\n' " + texts[-1])
        k = back(first)
        if masked[k - 1 : k] == "&" and masked[k - 2 : k - 1] == "|":
            k -= 1  # `|&`
        piped = masked[k - 1 : k] == "|" and masked[k - 2 : k - 1] != "|"
        if len(writers) > len(texts):  # a process substitution among the inputs
            if piped:
                _STATE["unparsed"] = True  # the pipe and the substitution, read as one stream: fail closed
                continue
            edits += [(o, o, _one_writer(writers) + " | ") for o in points]
            continue
        if piped:
            # Piped into: an echo or printf's text, then the inputs, as one stream in its place.
            pipe = p = k - 1
            while p and (masked[p - 1] not in ";&|\n(){}`" or (masked[p - 1] == "&" and _redirect_amp(masked, p - 1))):
                p -= 1  # a redirect's `&` (`2>&1`, `&>f`, `>&-`) is the producer's
            printer = _PLAIN_PRINTER.fullmatch(command[p:pipe])
            text = printer[2] if printer and not re.search(r"`|\$\(", printer[2]) else ""
            printed = _fed_texts(text) if text else []
            if "\\c" in text:  # echo stops at `\c`, with no newline; printf's %b too, unread
                stops = [t[: t.find("\\c")] for t in printed if "\\c" in t]
                printed = [] if text.lstrip().startswith("printf") else [*printed, *stops]
            if not printed and all(re.fullmatch(r"(?:''|\"\")+", t) for t in inputs):
                continue  # only empty lines after the pipe's text: the pipe rules judge the pipe as on main
            if not printed:
                _STATE["unparsed"] = True  # a stream the pipe rules can't read beside the inputs: fail closed
                continue
            stream = "".join(f"{t}'\n'" for t in texts)  # a here-string or here-document ends its text with one
            fed = " ".join(shlex.quote(t) + stream for t in dict.fromkeys(printed))
            edits.append((pipe - len(text.lstrip()), back(pipe), "printf '%s' " + fed))
            points = points[1:]
        elif len(inputs) == 1 and inputs[0].startswith("<<"):
            feeder = "cat " + inputs[0]  # one here-document: its body is the fed segment's (_stdin_programs)
            edits += [(o, o, feeder + " | ") for o in points]
            continue
        edits += [(o, o, "printf '%s\\n' " + " ".join(texts) + " | ") for o in points]
    # From the end, so each edit's place still holds. None overlap: a producer replaced holds no separator, so no
    # compound command starts inside it.
    for a, b, text in sorted(edits, reverse=True):
        command = command[:a] + text + command[b:]
    return command


def _stdin_procsub(m: re.Match[str], masked: str, closes: dict[int, int]) -> tuple[int, int] | None:
    """Where the process substitution the input redirect ``m`` (of :data:`_REDIRECT`, in ``masked``) reads from
    opens and closes: ``< <(…)``, ``<> <(…)``, ``<<(…)`` (zsh's), ``< =(…)`` (a file holding its output); None
    for any other redirect. On any descriptor, as a here-string is: a command in it may read that one
    (``{ sh <&3; } 3< <(…)``, ``{ exec <&3; sh; } 3< <(…)``)."""
    o = -1
    if m[1] in ("<", "<>") and masked[m.start(2) : m.start(2) + 2] in ("<(", "=("):
        o = m.start(2) + 1
    elif m[1] == "<<" and masked[m.end(1) : m.end(1) + 1] == "(":
        o = m.end(1)
    c = closes.get(o)
    return None if c is None else (o, c)


# A process substitution's text cut at a `)` that may not close it (:func:`_group_feeds` pairs parentheses, not
# words): a word-initial `#`, a comment (`<(printf x # )…`), or `case` where a command starts, a case pattern's
# (`<(case a in a) …;; esac)`, `<(if a; then case …`). Not `${#x}`, `$#`, nor `case` as an argument (`grep case f`).
_UNREAD_WRITER = re.compile(
    r"(?:^|[\s;&|()`])#"
    r"|(?:(?:^|[;&|()`\n{}])[ \t\n]*|(?<![\w$-])(?:then|do|else|elif|if|while|until|time|!)[ \t\n]+)"
    r"case(?=[\s;&|()]|$)"
)


def _one_writer(commands: list[str]) -> str:
    """One command that prints what ``commands`` print, in their order: the command itself, or a ``{ …; }`` group
    for several, or for one that holds several (``a; b``, ``a && b``), which the pipe rules can't read."""
    if len(commands) == 1 and re.search(r"[;&\n]|\|\|", _mask_quoted(commands[0])) is None:
        return commands[0]
    return "{ " + "; ".join(commands) + "; }"


def zsh_glued_groups(command: str) -> str:
    """``command`` with each brace group zsh reads in glued words written apart, as a reader that splits words at
    blanks needs it: ``{cat x}`` is ``{ cat x ; }``, ``f(){bash -s}`` is ``f(){ bash -s ; }``, ``{ cat x }`` is
    ``{ cat x ; }``. A command word's leading ``{`` is split off (but for a brace list's, see :data:`_LIST_WORD`),
    and each closing ``}`` (see :data:`_CLOSES_AFTER`) stands as a word after a ``;``. Quoted text, ``${…}``, a
    brace pair a word holds (``x.{md,bak}``, ``{}``, ``a{b}``) and a ``}`` glued to more of its word stay as they
    are. Where a command may start is read loosely (after a separator, ``(``, ``)``, a backquote or one of
    :data:`_STARTS_COMMANDS`), so a ``{`` zsh would refuse to parse there may be split too: a superset."""
    if "{" not in command and "}" not in command:
        return command
    masked = _mask_quoted(command)
    if "<<" in command:  # a here-document's body is text, not commands: blanked but for its line breaks
        for _at, _end, _expands, body, _body_end, past in _heredocs(command, even_dollars_escape=False):
            if body >= 0:
                masked = masked[:body] + re.sub(r"[^\n]", "\0", masked[body:past]) + masked[past:]
    out: list[str] = []
    n = len(masked)
    i = 0
    start = -1  # where the word being read starts; -1 between words
    braces: list[bool] = []  # the braces the word has open, True for a `${`
    parens: list[bool] = []  # the open parentheses, True for a substitution's (`$(`, `<(`, `>(`, `=(`)
    at_command = True  # a word starting here is a command word
    target = False  # the next word is a redirect's target
    ticked = False  # inside a backquoted command
    previous = ""  # the last word read

    def last_mark() -> str:
        return next((ch for piece in reversed(out) for ch in reversed(piece) if ch not in " \t"), "")

    while i < n:
        c = masked[i]
        if start < 0:
            if c in " \t":
                out.append(command[i])
                i += 1
                continue
            if c in ";&|\n()`<>":
                if c in "<>":
                    target = True
                elif c == "(":
                    parens.append(masked[i - 1 : i] in ("$", "<", ">", "="))
                    at_command, target = True, False
                elif c == ")":
                    at_command, target = not (parens.pop() if parens else False), False
                elif c == "`":
                    ticked = not ticked
                    at_command, target = ticked, False
                else:
                    at_command, target = True, False
                if c != "<" and c != ">":
                    previous = ""
                out.append(command[i])
                i += 1
                continue
            if c == "{" and at_command and not target:
                after = masked[i + 1 : i + 2]
                if after not in ("", " ", "\t", "\n", "}") and not _LIST_WORD.match(masked, i):
                    out.append("{ ")  # a group's `{`: the rest of the word starts its first command
                    i += 1
                    previous = "{"
                    continue
            start, braces = i, []
        if c == "\\":
            out.append(command[i : i + 2])
            i += 2
            continue
        if not any(braces) and c in " \t\n;&|<>()`":  # a `${…}` goes on past them
            word = masked[start:i]
            if target:
                target = False
            else:
                at_command = word in _STARTS_COMMANDS or previous == "repeat"
                previous = word
            start = -1
            continue
        if c == "{":
            braces.append(i > start and masked[i - 1] == "$" and not _escaped(masked, i - 1))
        elif c == "}" and braces:
            braces.pop()
        elif c == "}" and (i + 1 == n or masked[i + 1] in _CLOSES_AFTER or (ticked and masked[i + 1] == "`")):
            # A group's `}`: a `;` ends the command before it (none after a separator, a `{` that has one or another
            # `}`, which a `;` would make a command of its own for every reader after: `{ { …; } }`).
            if i > start:
                out.append(" ; }")
            else:
                out.append("}" if last_mark() in ("", ";", "&", "|", "\n", "{", "(", "}") else "; }")
            i += 1
            start, at_command, target, previous = -1, False, False, "}"
            continue
        out.append(command[i])
        i += 1
    return "".join(out)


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


def _env_split(args: list[str], i: int) -> tuple[str, int] | None:
    """The string ``env``'s split-string option at ``args[i]`` takes, and where its arguments go on; else None. Every
    spelling GNU and BSD env take: ``-S STR``, ``-SSTR``, ``-vS STR`` (a cluster's letters up to S), and
    ``--split-string`` or any prefix of it from ``--s`` (getopt takes an unambiguous one), with ``=STR`` or the next
    word."""
    a = args[i]
    nxt = (args[i + 1] if i + 1 < len(args) else "", i + 2)
    if a.startswith("--"):
        name, eq, value = a.partition("=")
        if len(name) < 3 or not "--split-string".startswith(name):
            return None
        return (value, i + 1) if eq else nxt
    if a.startswith("-") and len(a) > 1:
        for k, letter in enumerate(a[1:], 1):
            if letter in "uCP":
                return None  # an option that takes the rest of the cluster as its value
            if letter == "S":
                return (a[k + 1 :], i + 1) if a[k + 1 :] else nxt
    return None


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
        split = _env_split(args, i)
        if split is not None:  # BSD env's `\_` is a space
            text, after = split
            return _env_escape(_tokens(text.replace("\\_", " ")) + args[after:])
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


# The GitHub CLI's writers of its own settings, by command group (gh's aliases for a group folded in): what each
# writes is the owner's and runs on their next `gh` (#906 protects the folders; these calls spell no path, so before
# this only the run sandbox refused them). alias and config write config.yml in gh's config folder; auth writes
# hosts.yml, the login keychain and (setup-git) git's global config; extension writes gh's data folder (create, a
# new extension's folder where it runs, is the owner's step too). Reads stay a run's: alias list, config get|list,
# auth status|token, extension list|search|exec.
_GH_WRITES = {
    "alias": frozenset({"set", "delete", "import"}),
    "config": frozenset({"set"}),
    "auth": frozenset({"login", "logout", "refresh", "switch", "setup-git"}),
    "extension": frozenset({"install", "upgrade", "remove", "uninstall", "create", "browse"}),
}
_GH_GROUPS = {"extensions": "extension", "ext": "extension"}
# The groups whose writes go only to gh's config folder, so a run may aim them at a folder of its own.
_GH_CONFIG_ONLY = {"alias", "config"}
_GH_CONFIG_DIR_VAR = re.compile(r"^GH_CONFIG_DIR=")
# gh's command groups that change none of its own settings: after a word the shell may split, the first plain word
# must be one of these for the call to stay a run's (see _gh_split_hides).
_GH_OTHER_GROUPS = frozenset(
    {
        "api", "attestation", "browse", "cache", "co", "codespace", "completion", "gist", "gpg-key", "issue",
        "label", "org", "pr", "project", "release", "repo", "ruleset", "run", "search", "secret", "ssh-key",
        "status", "variable", "workflow",
        # gh 2.10x's groups with reads (their writers are judged by _gh_pathless_form), their aliases and help
        # topics: not copilot, never a read
        "accessibility", "agent", "agent-task", "agent-tasks", "agents", "discussion", "help", "licenses",
        "preview", "skill", "skills",
    }
)  # fmt: skip

# gh 2.10x's other writers that name no path, judged by _gh_pathless_form; kb_read_gate names each in its deny.
# `gh skill install|add` (and `update`, `publish` but for a `--dry-run`) writes an agent's skills folder: at project
# scope `.agents/skills`, `.claude/skills`… in the repository it runs in (the vault), at user scope the agents' own
# folders in the home folder; `publish --fix` rewrites the skills it finds. gh skill list|ls, search and
# preview|show only read.
GH_SKILLS = "the agents' skill folders (gh skill)"
_GH_SKILL_GROUPS = frozenset({"skill", "skills"})
# `gh repo set-default` writes the repository's .git/config (its remotes' gh-resolved key); `--view` only reads it.
GH_DEFAULT_REPO = "the repository's git config (gh repo set-default)"
# `gh copilot` runs the Copilot CLI, another agent, downloading it into gh's data folder first if it isn't on PATH
# (`--remove` deletes that copy): every call but its help (`gh copilot --help`, `gh help copilot`).
GH_COPILOT = "the Copilot CLI (gh copilot)"
_GH_HELP = frozenset({"--help", "-h"})


def _gh_words(words: list[str]) -> list[str] | None:
    """The arguments of the gh call ``words`` makes, directly or by a wrapper (as :func:`_git_words`); else None."""
    if _program(words[0]) == "gh":
        return words[1:]
    if _program(words[0]) in _GIT_WRAPPERS:
        for i, word in enumerate(words[1:], 1):
            if _program(word) == "gh":
                return words[i + 1 :]
    return None


def _security_words(words: list[str]) -> list[str] | None:
    """The arguments of the ``security`` call ``words`` makes, directly or by a wrapper (as :func:`_gh_words`)."""
    for i, word in enumerate(words):
        if _program(word) == "security":
            return words[i + 1 :]
        if i == 0 and _program(word) not in _GIT_WRAPPERS:
            return None
    return None


# What `security` (macOS's keychain tool) may do in a run, judged by the hooks only (hook_paths.KEYCHAINS): look an
# item up without printing its secret, list or verify. Every other subcommand, a made-up one included, is refused
# (review of #1011, round 2): it may change a keychain, its search list or its default, sign with a key it holds
# (`cms -S`) or print what it holds. A run's `gh` reads its login itself. Runs made no `security` call in 50 replayed
# transcripts.
_SECURITY_LOOKUPS = re.compile(r"find-[a-z-]*password")  # allowed without -w/-g, which print the password
_SECURITY_READS = {"find-certificate", "find-identity", "verify-cert", "show-keychain-info", "dump-trust-settings"}
_SECURITY_SETS = {"list-keychains", "default-keychain", "login-keychain"}  # with -s (or -d), they change the list


def _security_form(args: list[str]) -> str | None:
    """:data:`scout.kb.hook_paths.KEYCHAINS` unless a ``security`` call with ``args`` only looks up, lists or verifies:
    a ``find-*-password`` without ``-w``/``-g`` (the password itself), :data:`_SECURITY_READS`, ``authorizationdb
    read``, and ``list-keychains``/``default-keychain``/``login-keychain`` without ``-s`` or ``-d``; or no subcommand
    (its usage). Refused too: ``-i`` and ``-p`` (``-p`` implies ``-i``: commands come from stdin) and a command word the
    shell fills in at run time or expands. Else None."""
    from scout.kb import hook_paths
    from scout.kb.raw_read import fold

    rest = list(args)
    while rest and rest[0].startswith("-") and rest[0] != "-":
        letters = rest.pop(0).lstrip("-")
        if "i" in letters or "p" in letters or _gh_unread(letters):
            return hook_paths.KEYCHAINS  # interactive: its commands come from stdin
    if not rest:
        return None  # its usage
    command, options = rest[0], rest[1:]
    if _gh_unread(command):
        return hook_paths.KEYCHAINS
    command = fold(command)
    flags = "".join(o.lstrip("-") for o in options if o.startswith("-") and not o.startswith("--"))
    if _SECURITY_LOOKUPS.fullmatch(command):
        return hook_paths.KEYCHAINS if "w" in flags or "g" in flags else None
    if command in _SECURITY_SETS:
        return hook_paths.KEYCHAINS if "s" in flags or "d" in flags else None
    if command in _SECURITY_READS:
        return None
    if command == "authorizationdb" and options and fold(options[0]) == "read":
        return None
    return hook_paths.KEYCHAINS


def _gh_command_words(args: list[str]) -> tuple[list[str], list[str]]:
    """The words a gh call may take for its command, its group's subcommand next: read as gh reads them (an option
    with no ``=`` and no value of its own spelled in takes the next word, as ``-R repo`` does; gh can't tell a
    flag's kind before it knows the command) and as written (every option alone). Both, since which one gh takes
    depends on the option, and either may hide the other's command."""
    readings: list[list[str]] = []
    for takes_value in (True, False):
        words: list[str] = []
        skip = False
        for a in args:
            if skip:
                skip = False
            elif a == "--" or (a.startswith("-") and a != "-"):
                skip = takes_value and "=" not in a and a != "--"
            else:
                words.append(a)
        readings.append(words)
    return readings[0], readings[1]


def _gh_form(args: list[str], config_dir: str | None) -> str | None:
    """The protected form a gh call writes (:data:`scout.kb.hook_paths.GH_CONFIG` or ``GH_EXTENSIONS``, or one of
    :func:`_gh_pathless_form`'s), else None.
    ``config_dir`` is the ``GH_CONFIG_DIR`` the command itself gives gh, if any: an alias or config write there is a
    run's own when that folder is no protected root (the write gate's judgment, #906). A command word the shell
    fills in at run time, or expands as a brace list or a glob, counts as a write."""
    from scout.kb import hook_paths
    from scout.kb.raw_read import fold

    if _gh_split_hides(args):
        return hook_paths.GH_CONFIG
    as_gh_reads, as_written = _gh_command_words(args)
    for words in (as_gh_reads, as_written):
        group, verb = (words + ["", ""])[:2]
        if _gh_unread(group):
            if words is as_gh_reads:  # as written, `gh -R "$REPO" pr list` has `$REPO` first: only gh's reading counts
                return hook_paths.GH_CONFIG
            continue
        group = _GH_GROUPS.get(fold(group), fold(group))
        if group in _GH_WRITES and (_gh_unread(verb) or fold(verb) in _GH_WRITES[group]):
            if group == "extension":
                return hook_paths.GH_EXTENSIONS
            if group not in _GH_CONFIG_ONLY or not _gh_own_folder(config_dir):
                return hook_paths.GH_CONFIG
        elif found := _gh_pathless_form(group, verb, args):
            return found
    return None


def _gh_pathless_form(group: str, verb: str, args: list[str]) -> str | None:
    """:data:`GH_SKILLS`, :data:`GH_DEFAULT_REPO` or :data:`GH_COPILOT` when a gh call with ``args``, read as
    ``group`` (folded) and ``verb``, is one of those writers, else None. A verb the shell fills in or expands counts
    as a write; so does any such word among ``args`` when a flag decides (it may be ``--dry-run=false``). A call
    with ``--help`` or ``-h`` on, a verb the gate reads, only prints its help."""
    from scout.kb.raw_read import fold

    if group == "copilot":
        rest = [a for a in args if fold(a) != "copilot"]
        return None if len(rest) == len(args) - 1 and rest and set(rest) <= _GH_HELP else GH_COPILOT
    unread = _gh_unread(verb)
    verb = fold(verb)
    flags = [] if any(_gh_unread(a) for a in args) else _gh_flags(args)
    helped = not unread and _gh_flag_last(flags, "--help", "-h")
    if group in _GH_SKILL_GROUPS:
        if helped:
            return None
        if unread or verb in ("install", "add"):
            return GH_SKILLS
        dry_run = _gh_flag_last(flags, "--dry-run", "")
        if verb == "update" and not dry_run:
            return GH_SKILLS
        if verb == "publish" and (not dry_run or any(f.startswith("--fix") for f in flags)):
            return GH_SKILLS
        return None
    if group == "repo" and (unread or verb == "set-default"):
        view = _gh_flag_last(flags, "--view", "-v")
        unset = any(f.startswith("--unset") or (f[1:2] != "-" and "u" in f[1:]) for f in flags)
        return None if helped or (view and not unset and not unread) else GH_DEFAULT_REPO
    return None


# The options of gh's skill commands (and gh's own) that take a value: written without `=`, the next word is that
# value, never a flag (`gh skill publish --tag --dry-run` publishes, tagged `--dry-run`). gh rejects an option it
# doesn't know, so any other is a flag alone.
_GH_VALUE_FLAGS = frozenset(
    {
        "--agent", "--dir", "--pin", "--scope", "--tag", "--owner", "--jq", "-q", "--json", "--template", "-t",
        "--limit", "-L", "--page", "-R", "--repo", "--hostname",
    }
)  # fmt: skip


def _gh_flags(args: list[str]) -> list[str]:
    """The options among a gh call's ``args``, up to a ``--`` (gh takes what follows as operands), less the
    values of :data:`_GH_VALUE_FLAGS` written as the next word."""
    flags: list[str] = []
    value = False
    for a in args:
        if value:
            value = False
        elif a == "--":
            break
        elif a.startswith("-") and a != "-":
            flags.append(a)
            value = a in _GH_VALUE_FLAGS
    return flags


def _gh_flag_last(flags: list[str], long: str, short: str) -> bool:
    """Whether a gh boolean flag (``long``, or ``short``) is on, as its last mention leaves it (gh reads the last):
    on only when written alone or ``=true``. Any other mention turns it off: another value (``--dry-run=false``,
    ``-v=0``, ``-v=f``), or the short one in a cluster or with letters after it, which the gate doesn't read."""
    on = False
    for f in flags:
        name, eq, value = f.partition("=")
        if name == long or (short and name == short):
            on = not eq or value == "true"
        elif f.startswith(long) or (short and f.startswith(short)):
            on = False
    return on


def _gh_split_hides(args: list[str]) -> bool:
    """Whether a word the shell may split into several (a substitution, a variable, a brace list or a glob) comes
    before gh's command word, as an option or an option's value, with no command of :data:`_GH_OTHER_GROUPS` as
    the first plain word after it. Split, it may supply the group and leave the next word as its subcommand:
    ``gh --hostname {github.com,auth} login`` is ``gh --hostname github.com auth login``, and so is
    ``gh --hostname $(echo github.com auth) login``. ``gh -R $REPO pr list`` stays a run's. A quoted brace or glob
    is shielded, so plain; a quoted ``"$REPO"`` reads like an unquoted one and is judged the same way."""
    from scout.kb.raw_read import fold

    skip = False
    for i, a in enumerate(args):
        is_option = not skip and a.startswith("-") and a != "-"
        if (skip or is_option) and _gh_unread(a):
            if _gh_may_spell_copilot(a):
                return True
            after = (w for w in args[i + 1 :] if not (w.startswith("-") and w != "-") and not _gh_unread(w))
            return fold(next(after, "")) not in _GH_OTHER_GROUPS
        if not (skip or is_option):
            return False  # gh's command word: _gh_form reads it
        skip = is_option and "=" not in a and a != "--"
    return False


def _gh_may_spell_copilot(word: str) -> bool:
    """Whether ``word``, before gh's command word, may supply ``copilot``, which runs with any words after it: a
    word that spells it, a brace list one of whose words does (``{x,cop}ilot``), or a glob that matches the name
    (``*``, ``c*``, ``[c]opilot``: a file of that name in the folder). A glob that can't (``x*``, a jq ``.[0]``) is
    no such word, quoted or not (the gate sees both alike). A zsh qualifier may follow a glob (``*(N)``, ``c*(/)``),
    and :func:`_zsh_groups` glues it on as text (``*N``), so a glob any of whose beginnings matches the name counts;
    so does one with a group or a ``**`` (``**/c*`` matches in the folder itself), which fnmatch doesn't know.
    What a variable or substitution holds can't be read:
    ``gh -R "$REPO" pr list`` stays a run's (the run sandbox refuses the Copilot CLI's download into gh's data
    folder)."""
    import fnmatch

    from scout.kb import raw_read

    alternatives = raw_read.brace_expand(word)
    if alternatives is None:
        return True  # more words than the gate expands
    for alt in alternatives:
        folded = raw_read.fold(alt)
        if "copilot" in folded:
            return True
        if _dynamic(alt):
            continue
        if "(" in alt or "**" in alt:
            return True
        if any(c in alt for c in "*?["):
            pattern = python_glob(folded)
            if any(fnmatch.fnmatchcase("copilot", pattern[:end]) for end in range(1, len(pattern) + 1)):
                return True
    return False


def _gh_unread(word: str) -> bool:
    """Whether the shell turns a gh command word into words the gate can't read: a substitution or variable, a brace
    list (``gh {alias,} set``) or a glob (``gh al?as set``, ``gh conf[i]g``). A quoted one is shielded, so plain."""
    return _dynamic(word) or any(c in word for c in "{*?[")


# A GH_CONFIG_DIR value gh is sure to take as written: a plain absolute path (no `..`, nothing the shell or env
# rewrites, nothing quoted: _SHIELD's private-use characters mark a quoted glob, `$`, backtick or `~`).
_GH_PLAIN_FOLDER = re.compile(r"^/[^$`\\*?\[{~\ue000-\uf8ff]*$")


def _gh_own_folder(config_dir: str | None) -> bool:
    """Whether ``GH_CONFIG_DIR`` names a folder the run may write gh's settings in: a plain absolute path, with no
    ``..`` part, that the write gate lets the run write. Not a relative one (it may follow a ``cd`` the gate doesn't
    place), nor one built with ``~`` or ``$`` (``env GH_CONFIG_DIR=~/x`` hands zsh's gh the two letters, and a quoted
    ``'$HOME'/../..`` reaches gh as text it cleans to a folder of its own choosing). That refuses a plain
    ``$HOME/x`` or ``${HOME}/x`` too, a run's own folder or not: a safe over-deny, since the run can spell the path."""
    if config_dir is None or _PROTECT is None or not _GH_PLAIN_FOLDER.match(config_dir):
        return False
    if ".." in config_dir.split("/"):
        return False
    return _check(config_dir.rstrip("/") + "/config.yml", False, "/") is None


def _gh_config_dir(assignments: list[str]) -> str | None:
    """The value the last ``GH_CONFIG_DIR=`` of ``assignments`` gives gh, else None."""
    values = [a.split("=", 1)[1] for a in assignments if _GH_CONFIG_DIR_VAR.match(a)]
    return values[-1] if values else None


def _env_gh_config(args: list[str], rest: list[str]) -> str | None:
    """The ``GH_CONFIG_DIR`` ``env ARGS`` gives the command ``rest`` it runs (as :func:`_env_escape` splits them).
    When ``rest`` isn't the tail of ``args`` (a split string made it), which word came from where is unclear: None,
    so gh's own folder."""
    if not rest or args[len(args) - len(rest) :] != rest:
        return None
    return _chain_gh_config(args[: len(args) - len(rest)], None)


def _chain_gh_config(chain: list[str], value: str | None) -> str | None:
    """The ``GH_CONFIG_DIR`` a command runs with after ``chain``, the words in front of it (assignments, wrappers,
    ``env`` and their options), given ``value`` before them; None for gh's own folder. Read in order: an assignment
    sets it, any other word that names it unsets it (``env -u GH_CONFIG_DIR``, ``--unset=…``), and a word that may
    clear or rebuild the environment drops it: ``sudo``, ``env -i`` or ``-``, a split string (``-S``, ``--s…``),
    ``--i…``. Over every wrapper's words, not only env's: one that isn't env's only over-denies."""
    for w in chain:
        if _GH_CONFIG_DIR_VAR.match(w):
            value = w.split("=", 1)[1]
        elif (
            "GH_CONFIG_DIR" in w
            or _program(w) == "sudo"
            or w == "-"
            or w.startswith(("--s", "--i"))
            or (w[:1] == "-" and w[1:2] != "-" and ("i" in w[1:] or "S" in w[1:]))
        ):
            value = None
    return value


# How _PROTECT is asked about a path: False, a write of that path; True, its removal (or a move away from it);
# TREE (defined above), a folder written anywhere below (an extract's, ditto's target); PREFIX, a name the program
# writes files that start with (split's ``x`` makes ``xaa``, ``xab``…); FOLLOWS, a TREE whose folder links the
# program writes through (``ditto -x``). All three are truthy: a caller that knows only writes and removals takes
# them as the stricter one.
PREFIX = "prefix"
FOLLOWS = "follows"
# HOLDS: a path an inline program that removes or moves something names, when the gate can't tell what it takes:
# judged only for a git dir in it or at it (scout.kb.hook_paths.holds_bare_repository), never as the removal of a
# protected folder, so naming the vault's top and removing a file in it passes (review of #985, round 3, F2).
HOLDS = "holds"
# NAMES: any other string such a program names (a join base, a `dir=`, a variable's value, an argv word): judged
# without a walk, only for a git dir at it or in it, or one a worktree's `.git` file names below it
# (scout.kb.hook_paths.names_linked_git_dir). HOLDS is kept for what a removing call itself takes, a literal as
# its first argument (review of #985, round 4: `os.remove(os.path.join('/tmp', 'x'))` walked /tmp).
NAMES = "names"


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
_REMOVERS = {"rm", "rmdir", "unlink", "shred", "mv", "trash"}  # trash: macOS, moves to the Trash (round 2, item 2)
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
    "unclosed": False, "bash": False, "named": False, "differs": False, "bash_scan": 0, "second": 0,
    "link_maker_ran": False, "ditto_followed": 0, "pipe_since_ditto": False, "walks_open": 0,
    "parsing": False, "fs_changed": "", "links": [], "expanded": set(), "lists": [], "git_env": False, "made": [],
    "gone": [], "makes": None, "mktemp_nonce": "", "mktemps": set(), "mktemp_calls": 0, "command": "",
    "glob_options": None, "arith_facts": {}, "home": None, "engine_clones": [], "texts": [], "redefined": frozenset(),
    "joins_even": "", "even_runs": False,
    "run_path": "", "made_links": [], "opaque_trees": [], "link_refusal": None, "place": None, "session_cwd": None,
    "made_folds": [], "made_set": set(), "made_ops": set(), "link_steps": 0, "link_spellings": [],
    "opaque_spellings": [], "opaque_first": [], "scanned": {}, "scan_left": 0, "fold_cache": {}, "reorders": False,
    "words": {}, "sure": {}, "args": [], "printed": [], "shifts": 0, "functions": {}, "calls": 0, "literals": 0,
    "defining": False, "aliased": set(), "sourced": False, "env_reader": None, "late_source": None, "locals": [],
    "escaped": [], "body_depths": [],
    "hashed": {}, "found": [],
    "procsubs": [], "fed_group": None, "no_program": False, "plain_only": {}, "fill_cwd": "",
    "filled_strings": None, "seg_stdin": None, "seg_cwd": "", "seg_oldpwd": None, "seg_stack": [], "walk_stdin": None,
    "walk_folders": [], "walk_stack": [], "cdpath_set": False, "text_reads": {},
    "carries_oldpwd": False, "named_dirs": False, "sets_functions": False, "paren_words": set(),
    "group_words": set(), "flag_words": {},
    "gone_words": set(), "split_words": set(), "quoted_words": set(), "null_glob": False, "extended_glob": False,
}  # fmt: skip
_VAR = re.compile(r"\$\{(\w+)\}|\$(\w+)")
# An interpreter given its program inline or on stdin: a python may end in d, m, t or w (python3.13t, python3.7m,
# pythonw) and a build suffix (python3-intel64, as macOS installs it). python3-config counts as well: a copy of
# python by that name runs code, and the real one, given only its own flags, is let through (_PYTHON_CONFIG_FLAGS).
_INTERPRETER = re.compile(
    r"^(python[0-9.]*[dmtw]*[0-9.]*(-(intel64|arm64|dbg|config))?|pypy[0-9.]*(-(intel64|arm64|dbg|config))?|perl[0-9.]*"
    r"|node|nodejs|ruby|php|deno|bun)$"
)
# What python3-config itself takes: a call giving these and nothing else prints build settings, and runs no code.
_PYTHON_CONFIG_FLAGS = {"--prefix", "--exec-prefix", "--includes", "--libs", "--cflags", "--ldflags",
                        "--extension-suffix", "--abiflags", "--configdir", "--embed", "--help"}  # fmt: skip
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
# What an inline program does that removes or moves a file or folder: each path it names is then judged as a
# removal too (_program_escape), so `os.rename('C', 'T/gone')` of a folder holding a bare repository is refused as
# `mv C T/gone` is (review of #985, round 2, item 1). A str's .replace() is too common to count; a Path's does.
_PROGRAM_REMOVES = re.compile(
    r"""\bos\.(?:replace|renames?|remove|unlink|rmdir|removedirs)\s*\(
    |\bshutil\.(?:move|rmtree)\s*\(
    |\.(?:rename|unlink|rmdir)\s*\(|\bPath\s*\([^()]*\)\s*\.replace\s*\(
    |\b(?:rename|rm|rmdir|unlink)Sync\b|\bfs(?:\.promises)?\.(?:rename|rm|rmdir|unlink)\b
    |\bFile\.(?:rename|delete|unlink)\b|\bFileUtils\.(?:mv|move|rm\w*|remove\w*)\b|\bDir\.(?:rmdir|delete|unlink)\b
    |\bDeno\.(?:remove|rename)\w*\b
    |\b(?:rename|rmdir|unlink|rmtree|remove_tree)\s*\(|\b(?:rename|rmdir|unlink|rmtree|remove_tree)\s+(?=\\?[$"'@])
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
# And the owner's Hugging Face login (scout.kb.hook_paths.hf_token_files) and an agent CLI's sign-in file
# (hook_paths.AGENT_TOKEN_FILES, plan 2C.5), as an inline program would spell them, and the folder that holds
# that file: a program can glob or list its way to it without its name (#911 review, S1). `antigravity-cli` as a
# whole word only (not `antigravity-client`: round 2).
_SECRET_WORDS = re.compile(
    r"\.scout-secrets|SCOUT_SECRETS_DIR|huggingface[/\\]+(?:token|stored_tokens)\b|HF_TOKEN_PATH"
    r"|antigravity-oauth-token|(?<![\w-])antigravity-cli(?![\w-])|(?<![\w.-])(?:oauth_creds|google_accounts)\.json\b",
    re.IGNORECASE,
)
# And `.gemini`, the folder above it, as a folder name (`~/.gemini`, `'.gemini'`; not the model's name in prose
# or `x.gemini`), in a program that names a home folder too, or run from a folder whose `.gemini` holds a secret
# (a run home): a relative `.gemini/…` under the vault, or a URL's path, isn't the sign-in's folder (#911 review,
# round 2).
_GEMINI_FOLDER = re.compile(r"(?<![\w.-])\.gemini(?![\w.-])", re.IGNORECASE)
# And the other agent CLIs' folders (hook_paths.AGENT_CLI_DATA) by the same rule: a home folder spelled too, or run
# from a folder whose one is protected (a home). `.gemini` is the check above. Only as a path part: after a `/`, a
# `\`, a `~` or a quote, and never a method (`db.cursor()`). The shared skills folder (`.agents/skills`, read back in
# hook_paths.AGENT_DIRS_READABLE) is none.
_AGENT_FOLDER = re.compile(
    r"(?<=[/\\~'\"`])\.(?:codex|grok|cursor|agents(?![/\\]+skills(?![\w.-])))(?![\w.-])(?!\s*\()",
    re.IGNORECASE,
)
_HOME_REFERENCE = re.compile(
    r"~|\bHOME\b|home(?:dir)?\s*\(|expanduser|getpwuid|pw_dir|USERPROFILE|/Users/|/home/|/var/root\b",
    re.IGNORECASE,
)
# A glob part in a program that matches the sign-in's folder or file without spelling either (`'/.gem*/*/*tok*'`:
# #911 review, round 8): one with a letter or digit outside its brackets, so `*` or a regex's `[a-z]*` is none.
_TOKEN_GLOB_PART = re.compile(r"[^\s/\\'\"`,;()+{}=]*[*?\[][^\s/\\'\"`,;()+{}=]*")
_TOKEN_NAMES = (".gemini", "antigravity-cli", "antigravity-oauth-token")


def _globs_to_token(program: str) -> bool:
    """Whether a glob part in ``program`` matches a name on the agent sign-in's path (:data:`_TOKEN_NAMES`)."""
    import fnmatch

    for m in _TOKEN_GLOB_PART.finditer(program):
        part = m[0].lower()
        if re.search(r"[a-z0-9]", re.sub(r"\[[^\]]*\]", "", part)) and any(
            fnmatch.fnmatchcase(name, part) for name in _TOKEN_NAMES
        ):
            return True
    return False


_TELEGRAM_AFTER = re.compile(r"""^[\s'"/,)+]*(?:telegram-bot-token|telegram-chat-id)\b""")
# The owner's credential files (scout.kb.hook_paths.credential_paths), as an inline program would spell them. Only
# ~/.ssh's config, known hosts and public keys, spelled whole right after `.ssh/` and ending the path, stay readable
# (hook_paths.SSH_READABLE): `os.path.join(home, ".ssh", "config")` is denied too, as the gate can't follow it.
# Any `.docker` counts: `os.path.join(home, ".docker", "config.json")` spells the file in parts. Only as a path
# part, though: after a path or string boundary and before none of a host name's characters, so a URL
# (`docs.aws.amazon.com`, `hub.docker.com`) or a note's prose naming one is no credential read. The words without
# a dot count only after `.config/` (gcloud's folder, git's credential store). A bare "gcloud" string counts only in
# a program that also spells `.config` (`os.path.join(home, ".config", "gcloud")`): prose, a note's folder or
# `subprocess.run(["gcloud", "version"])` naming it is none. A program that writes one of these
# (hook_paths.credential_config) spells it too, so it is refused here before its write is judged.
_CREDENTIAL_WORDS = re.compile(
    r"(?:^|(?<=[/\\'\"`\s,(\[{+~=:]))\.(?:ssh|aws|gnupg|netrc|docker|kube|git-credentials)(?![\w.-])"
    r"|\.config[/\\]+(?:gcloud|git[/\\]+credentials)(?![\w.-])",
    re.IGNORECASE,
)
# A string of its own that names a credential folder only beside its parent: "gcloud" with `.config`, "Keychains"
# with `Library` (a word the program spells anywhere).
_CREDENTIAL_PARTS: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (re.compile(r"(?<=['\"])gcloud(?=['\"])", re.IGNORECASE), re.compile(r"\.config(?![\w-])", re.IGNORECASE)),
)
# The owner's keychains (hook_paths.keychain_dirs), as an inline program would spell them: `Library/Keychains`, or
# "Keychains" as a string of its own in a program that also spells `Library`.
_KEYCHAIN_WORDS = re.compile(r"Library[/\\]+Keychains(?![\w.-])", re.IGNORECASE)
_KEYCHAIN_PART = (re.compile(r"(?<=['\"])Keychains(?=['\"])", re.IGNORECASE), re.compile(r"Library", re.IGNORECASE))
_SSH_READABLE_AFTER = re.compile(r"^[/\\]+(?:config|known_hosts[\w.\-]*|[\w.@\-]+\.pub)(?![\w.@\-/\\])", re.IGNORECASE)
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


def _set_var(name: str, values: list[str]) -> None:
    if name != _SUBST_NAME:
        _STATE["vars"][name] = values


# `${NAME:=word}`, `${NAME=word}`, zsh's `${NAME::=word}`: an expansion that also sets NAME.
_SETS_IN_EXPANSION = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*):{0,2}=")
# `$NAME`, `${NAME}`: an expansion that only reads NAME.
_READS_NAME = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*")
_NAME_IN_WORD = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*")


def _unfollowed_env_names(words: list[str]) -> set[str]:
    """The option variables (scout.kb.other_reads.ENV_NAMES) ``words`` set in a way the gate doesn't follow:
    ``UNZIP+=…`` (appended to whatever it held), ``UNZIP[0]=…``, ``: ${UNZIP:=…}``. Each then holds a value the
    gate can't read, which fails closed (review of #872, F1)."""
    from scout.kb.other_reads import ENV_NAMES

    names: set[str] = set()
    for word in words:
        m = _ASSIGN_ANY.match(word)
        if m is not None and (m[2] or m[3] == "+="):
            names.add(m[1])
        names.update(_SETS_IN_EXPANSION.findall(word))
    return names & ENV_NAMES


def _named_env_names(words: list[str]) -> set[str]:
    """The option variables a segment names anywhere but in a plain ``NAME=value``: the shell has more ways to
    set one than the gate follows (``IFS= read -r UNZIP``, ``printf -vUNZIP``, ``print -v UNZIP``, ``typeset -T
    UNZIP unz``, ``zstyle -s :x y UNZIP``), so each such name holds a value the gate can't read. Not a name that
    is only read (``$UNZIP``), ``export``'s and ``unset``'s operand, or a word ``echo`` and ``printf`` print
    (review of #872, round 2)."""
    from scout.kb.other_reads import ENV_NAMES

    rest = list(words)
    while rest and (rest[0] in _KEYWORDS or _ASSIGN_ANY.match(rest[0])):
        rest = rest[1:]
    command = rest[0] if rest else ""
    if command in ("echo", "printf") and not any(w.startswith("-v") for w in rest[1:]):
        return set()
    names: set[str] = set()
    for word in rest:
        if _ASSIGN.match(word) or (command in ("export", "unset") and word in ENV_NAMES):
            continue
        bare = _READS_NAME.sub("", word)
        names.update(_NAME_IN_WORD.findall(bare))
        if bare.startswith("-"):  # an option with its name attached (`printf -vUNZIP`)
            names.update(name for name in ENV_NAMES if bare.endswith(name))
    return names & ENV_NAMES


def _record_vars(words: list[str], redirected: Sequence[str] = ()) -> None:
    """Remember what this segment sets (:func:`_record_plain_vars`), then the option variables it sets in a way
    the gate doesn't follow, or only names, as unknown. ``redirected`` holds its redirects' targets and
    here-strings, where an expansion sets one too (``> "${UNZIP:=…}"``)."""
    _record_plain_vars(words)
    for name in _unfollowed_env_names([*words, *redirected]) | _named_env_names(words):
        _set_var(name, [SUBST])


def _record_plain_vars(words: list[str]) -> None:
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
    elif words[0] in ("for", "select") and len(words) >= 2:
        values = [v for w in words[3:] for v in _substitute(w)] if words[2:3] == ["in"] else [SUBST]
        values += [""] if words[0] == "select" else []  # an answer that is no item's number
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
        if python and (a.startswith("-m") and a[2:] or a in _MODULE_FLAGS and i + 1 < len(args)):
            from scout.kb.program_reads import STDIN_MODULES, WRAPPER_MODULES, timeit_programs

            module, rest = (a[2:], args[i + 1 :]) if a[2:] else (args[i + 1], args[i + 2 :])
            while module in WRAPPER_MODULES and "-m" in rest[:-1]:  # `-m cProfile -m timeit …`
                at = rest.index("-m")
                module, rest = rest[at + 1], rest[at + 2 :]
            if module == "timeit":
                return programs + timeit_programs(rest), False  # `-m timeit -s 'stmt' 'stmt'`: inline Python
            if module in STDIN_MODULES:
                return programs, True  # `-m code <<X`: a REPL that runs stdin
            return programs, False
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


def _echo_alone(fed: str) -> bool:
    """Whether the segment piped in is one ``echo`` or ``printf`` and nothing more: no ``;``, ``|`` or ``&``
    outside quotes, and no ``$(…)`` or backquote outside single quotes."""
    if not re.match(r"\s*(?:echo|printf)\s", fed):
        return False
    quote, i = "", 0
    while i < len(fed):
        c = fed[i]
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\":
            i += 1
        elif c == "`" or fed.startswith("$(", i):
            return False
        elif quote == '"':
            quote = "" if c == '"' else quote
        elif c in "'\"":
            quote = c
        elif c in ";|&":
            return False
        i += 1
    return quote == ""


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
    """The here-document bodies this segment's command reads on its stdin, as it gets them: an unquoted
    delimiter's body has its ``\\``, ``\\$`` and ``\\``` unescaped and each ``\\<newline>`` gone. Judged as written,
    ``sh <<EOF`` with ``cat know\\\\`` and ``ledge-base/…`` on two lines read as two harmless commands, while sh
    got ``cat know\\<newline>ledge-base/…``, one (#911 review, round 8, B3). Its ``$`` stay as written."""
    bodies: list[tuple[str, bool]] = _STATE["bodies"]
    return [
        _heredoc_expanded(bodies[int(m[1])][0]) if bodies[int(m[1])][1] else bodies[int(m[1])][0]
        for m in _HD_MARK.finditer(segment)
        if int(m[1]) < len(bodies)
    ]


_BODY_ESCAPE = re.compile(r"\\([\\$`\n])")


def _heredoc_expanded(body: str) -> str:
    """An unquoted here-document's body with its backslashes as the shell reads them: ``\\`` before ``\\``, ``$``,
    a backquote or a newline is removed (the newline with it), any other stays (bash, zsh, sh)."""
    return _BODY_ESCAPE.sub(lambda m: "" if m[1] == "\n" else m[1], body)


def _program_writes(program: str) -> bool:
    if _PROGRAM_WRITES.search(program) or _PROGRAM_REMOVES.search(program):
        return True
    return _OPEN_CALL.search(program) is not None and _WRITE_MODE.search(program) is not None


def _write_targets(program: str) -> set[str]:
    """The string literals inside a writing call's arguments (``open('x', 'w')``, ``Path('x').write_text``)."""
    out: set[str] = set()
    for m in _WRITE_TARGET_CALL.finditer(program):
        end = min(_zsh_close(program, m.end(), "(")[0], m.end() + 2000)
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


def _program_escape(program: str, cwd: str, depth: int = 0, argv: Sequence[str] = ()) -> str | None:
    """Whether an inline program writes what decides which checks run, or reads a secret (a run's call only)."""
    from scout.kb import hook_paths

    joined = _ADJACENT_LITERALS.sub("", program)
    if _SECRET is not None:
        for m in _SECRET_WORDS.finditer(joined):
            if not _TELEGRAM_AFTER.match(joined[m.end() : m.end() + 64]):
                return hook_paths.SECRETS
        if (_GEMINI_FOLDER.search(joined) or _globs_to_token(joined)) and (
            _HOME_REFERENCE.search(joined) or _SECRET(cwd + ".gemini", True) is not None  # from a home: relative
        ):
            return hook_paths.SECRETS
        for m in _AGENT_FOLDER.finditer(joined):
            if _HOME_REFERENCE.search(joined) or _SECRET(cwd + m[0], True) is not None:  # from a home: relative
                return hook_paths.AGENT_CLI_DATA
        for m in _CREDENTIAL_WORDS.finditer(joined):
            if not (m[0].casefold() == ".ssh" and _SSH_READABLE_AFTER.match(joined[m.end() : m.end() + 256])):
                return hook_paths.CREDENTIALS
        if any(part.search(joined) and parent.search(joined) for part, parent in _CREDENTIAL_PARTS):
            return hook_paths.CREDENTIALS
        if _KEYCHAIN_WORDS.search(joined) or all(rx.search(joined) for rx in _KEYCHAIN_PART):
            return hook_paths.KEYCHAINS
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
    written: list[str] = []
    for path in _inline_paths(joined):
        if _dynamic(path):
            continue  # "$" in a program's string isn't a shell variable (must-fix 2c)
        if _basename(path.rstrip("/")) in _INVOKED and path not in targets:
            continue  # scripts/scoutctl run, not written (must-fix 2d)
        written.append(path)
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
    # A program that removes or moves: what a call takes as a literal is judged for a git dir at it, in it or up to
    # three levels below it (HOLDS), as `mv`/`rm -rf` of it would be (review of #985, rounds 2 and 3). What else it
    # may take is a guess (`d = 'code'; os.rename(d, 'gone')`, its argv), so every other string it holds and every
    # argv word is judged without a walk (NAMES): a git dir at it or in it, or one a worktree's `.git` file names
    # below it. A join base like `/tmp` is no removal of /tmp (round 4). Neither is judged as the removal of a
    # protected folder: a program that names the vault's top and removes a file in it passes (round 3, F2). A
    # name without a `/` counts only when it is there in the folder the program runs in. Last, so a write the
    # checks above refuse keeps their wording.
    if _PROGRAM_REMOVES.search(joined) is not None:
        taken = _removal_targets(joined)
        for path in _removal_candidates(joined, argv, cwd, written):
            found = _check(path, HOLDS if path in taken else NAMES, cwd)
            if found is not None:
                return found
    return None


# A literal a removing call takes itself: its first argument (`shutil.rmtree('code')`, `rename 'C', …`), also as
# `src=`/`path=` or wrapped in `Path(…)` (review of #985, round 4, 4c), or the path a pathlib call is made on
# (`Path('code').rename(…)`). Only when the argument is that string alone: `Path('/tmp') / 'x'`, `Path('/tmp',
# 'x')`, `'/tmp' + …` or `Path('/tmp').joinpath('x')` takes something below it, and walking the base finds Claude
# Code's git-shaped scratch folders in /tmp (review of #985, round 4, re-review 2).
_TAKEN_LITERAL = re.compile(
    r"""\s*\(?\s*(?:(?:src|path|source)\s*=\s*)?
    (?:(?:pathlib\s*\.\s*)?Path\s*\(\s*(['"])([^'"\s]+)\1\s*\)|(['"])([^'"\s]+)\3)
    \s*(?=[,);]|$)""",
    re.VERBOSE,
)
_PATH_TAKEN = re.compile(r"""\bPath\s*\(\s*(['"])([^'"\s]+)\1\s*\)\s*\.\s*(?:rename|replace|unlink|rmdir)\s*\(""")


def _removal_targets(program: str) -> set[str]:
    """The literals a removing program's calls take as what they remove or move (:data:`_TAKEN_LITERAL`): those
    are walked for a git dir below (HOLDS); its other strings only looked at (NAMES)."""
    out = {m[2] for m in _PATH_TAKEN.finditer(program)}
    for m in _PROGRAM_REMOVES.finditer(program):
        taken = _TAKEN_LITERAL.match(program, m.end())
        if taken is not None:
            out.add((taken[2] or taken[4]).strip())
    return out


def _program_argv(words: list[str], program: str) -> list[str]:
    """The words an inline program gets as its argv (``python3 -c PROG code``, ``node -e PROG code``, ``ruby -e
    PROG code``): those after the program's own word in the command. Empty when it came from elsewhere (stdin)."""
    for i, word in enumerate(words):
        if word == program or (word.startswith("-") and word.endswith(program) and len(word) > len(program)):
            return words[i + 1 :]
    # The word as the command holds it may differ from the program read out of it (`\$ARGV`): after the last
    # -c/-e value then.
    after = None
    for i, word in enumerate(words):
        if re.fullmatch(r"-[A-Za-z]*[ceEr]|--eval|--print", word):
            after = i + 2
        elif re.fullmatch(r"-[ceEr].+", word):
            after = i + 1
    return words[after:] if after is not None else []


def _removal_candidates(program: str, argv: Sequence[str], cwd: str, written: list[str]) -> list[str]:
    """What a removing program may take (:func:`_program_escape`): the paths already judged as written, then each
    whitespace-free string literal and each argv word that isn't an option. One without a ``/`` only when it is
    there in ``cwd`` (``'code'``, not ``'utf-8'``), so a program's other strings cost no walk."""
    out = list(dict.fromkeys(written))
    for text in [
        *(lit[1].strip() for pattern in _PATH_LITERALS[:2] for lit in pattern.finditer(program)),
        *(a for a in argv if not a.startswith("-")),
    ]:
        if not text or any(ch.isspace() for ch in text) or _dynamic(text) or text in out:
            continue
        if "/" in text or text.startswith("~"):
            out.append(text)
        elif text not in (".", ".."):
            # A relative cwd (after a `cd sub`) is below the session's folder, as _PROTECT resolves it.
            base = cwd if cwd.startswith("/") else os.path.join(_STATE["session_cwd"] or "", cwd)
            if base.startswith("/") and os.path.lexists(os.path.join(base, text)):
                out.append(text)
    return out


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


# What a shell, an interpreter or the loader reads from a file the environment names: set for the one command, or
# exported (`export BASH_ENV=knowledge-base/x.md; bash -c true`), each is a file the next program may read.
_STARTUP_NAMES = frozenset({
    "BASH_ENV", "ENV", "ZDOTDIR", "PYTHONSTARTUP", "NODE_OPTIONS", "PERL5OPT", "RUBYOPT", "LD_PRELOAD",
    "DYLD_INSERT_LIBRARIES", "INPUTRC", "PROMPT_COMMAND",
})  # fmt: skip


def _assigned_reads(words: list[str], stripped: Any, cwd: str) -> list[tuple[str, str, str]]:
    """UNMODELLED targets for the paths an assignment hands the program it runs: every value of a prefix
    assignment (`BASH_ENV=knowledge-base/x.md bash -c true`, `ENV=… sh -i`, whose shell is a prefix the
    command's words leave out), and, set alone or exported, a startup file's name (_STARTUP_NAMES)."""
    from scout.kb import raw_read

    where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
    bare = [w for w in words if w not in raw_read._KEYWORDS]
    alone = not stripped.words and all(_ASSIGN.match(w) for w in bare)
    exported = bool(stripped.words) and stripped.words[0] in ("export", "declare", "typeset", "local", "readonly")
    if exported:
        values = [w.partition("=")[::2] for w in stripped.words[1:] if _ASSIGN.match(w)]
    else:
        values = list(stripped.assignments)
    out: list[tuple[str, str, str]] = []
    for assigned, value in values:
        if (alone or exported) and assigned not in _STARTUP_NAMES:
            continue
        out += [(_brace_superset(w), where, UNMODELLED) for w in _operand_spellings(value)]
    return out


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
            targets += [(word, where, how) for word in operands]
            if whole:
                linked.update((word, where) for word in operands or ["."])  # a recursive search's own `.`
    targets += _assigned_reads(words, stripped, cwd)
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
        tool = raw_read.archive_tool(name, stripped.words[1:])
        if tool is not None and not raw_read._other_models(tool[0]):
            # What it archives or compresses, placed as a lister's root (`tar -cf - .`, `zip -r x.zip ~/link`,
            # `xar -cf x.xar .`, `python3 -m zipfile -c x.zip .`).
            where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
            inputs, _lists = raw_read._archive_inputs(*tool)
            targets += [(word, where, "covers") for word in inputs if word != raw_read._UNSEEN]
        config = name.endswith("-config") and all(_unquoted(w) in _PYTHON_CONFIG_FLAGS for w in stripped.words[1:])
        if name.startswith("python") and not config and (_python_launch(stripped.words[1:]) or ("",))[0] == "?":
            targets.append(("", cwd, "deny"))  # a long option the launch parse doesn't know (fail closed)
        if _built_program(name, stripped.words[1:], segment, fed):
            targets.append(("", cwd, BUILT_COMMAND))  # `python3 -c "print('$v')"`: the shell writes part of it
        # A program the gate can't name: `$((i * 2))` (arithmetic, a pattern or a test) names none, and a function's
        # body is judged on its own (`f(){ …; }; f x`).
        named = not _STATE["no_program"] and stripped.words[0] not in _STATE["functions"]
        unmodelled = named and raw_read.unmodelled_program(name)
        script = named and _script_word(stripped.words[0], cwd)
        where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
        if unmodelled and not script:
            # A program no read model covers may read any operand it is given (`aa archive -d knowledge-base`):
            # each word, and each path it spells (_operand_spellings), is judged as a path it may read. One whose
            # only reads of a file are through some options (`date -f F`, not `date -r F`) has those judged.
            through = raw_read.option_reads(name, stripped.words[1:])
            args = stripped.words[1:]
            for i, word in enumerate(args) if through is None else enumerate(through):
                message = through is None and _is_message(args, i)
                targets += [(_brace_superset(w), where, UNMODELLED) for w in _operand_spellings(word, message=message)]
        if (
            (unmodelled or script)
            and raw_read.program_name(name) not in raw_read._JUDGED_ELSEWHERE
            and _kb_code_handed(stripped.words[1:], [*(stdin or []), *_segment_bodies(segment)])
        ):
            targets.append(("", cwd, "deny"))  # `./mypython -c 'open("knowledge-base/a.md")'`: code it may run
        scoutctl = _scoutctl_args(name, stripped.words[1:])
        loads = _python_scout_reads(name, stripped.words[1:], programs or [])
        if scoutctl is not None or loads is not None:  # `scoutctl lab standing set t --file knowledge-base/x.md`
            from scout.kb.other_reads import scoutctl_reads

            where = cwd if stripped.chdir is None else _into(cwd, _substitute(stripped.chdir)[0])
            words = [*scoutctl_reads(scoutctl or []), *(loads or [])]
            targets += [(word, where, "file") for word in words]
    for word, where, how in [*targets, *roots]:
        if how == "deny":
            return KB_READ  # a program naming the KB where the scan can't judge it (_other_targets)
        if how in (BUILT_COMMAND, SQLITE_UNCHECKED):
            return how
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
    if raw_read.program_name(name) in ("sqlite3", "sqlite") and fed is not None and _echo_alone(fed):
        texts = [fed]  # SQL has its `;` in quotes: still one echo or printf (#911 review, round 3)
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
    sqlite = raw_read.program_name(name) in ("sqlite3", "sqlite")
    # sqlite3 runs `$XDG_CONFIG_HOME/sqlite3/sqliterc` first: one the command or an earlier one sets is a folder the
    # gate doesn't protect (#911 review, round 5).
    xdg = sqlite and ("XDG_CONFIG_HOME" in _prefix_assignments(stripped) or "XDG_CONFIG_HOME" in _STATE["vars"])
    # Kept from #1001's stopgap, which shipped first: stdin handed to a sqlite3 that never reads it (a SQL operand,
    # `-version`) is refused all the same, and so is a word the shell fills in or splits at run time (`IFS=,;
    # x=':memory:,.shell …'; sqlite3 $x`, or `$x` holding `-init F`): the model reads the words as written.
    handed = fed is not None or redirected or bool(stdin) or _HD_MARK.search(segment) is not None
    filled = sqlite and any(c in w for w in [*stripped.words, *(words or [])] for c in "$`")
    unchecked = other.sqlite_refused or (other.sqlite_stdin and redirected) or (other.sqlite_no_stdin and handed)
    if unchecked or filled or xdg:
        out.append(("", where, SQLITE_UNCHECKED))  # judged first: its own deny text says why
    if any(n.startswith("PYTHON") for n, _v in stripped.assignments):  # PYTHONSTARTUP, PYTHONPATH…: code not here
        out.append((PROGRAM_PATH, where, "file"))
    built_run = program.runs_built  # the program as the shell passes it decides (the quoted parse blanks `{[`)
    if built_run and _names_what_runs_guard(_STATE.get("command", segment)):
        out.append(("", where, BUILT_COMMAND))  # `subprocess.run([sys.argv[1], "push"])` with `git` in the command
    from scout.kb.raw_read import compressor_stdout_dests

    dests = [*other.dests, *compressor_stdout_dests(name, args, writes or [])]  # `gzip -c a > knowledge-base/a.gz`
    into_kb = any(_judge_read(dest, where, "dest", oldpwd) == KB_READ for dest in dests)
    if into_kb and into_kb_counts(other):
        out += [(word, where, KB_SOURCE) for word, _how in other.reads]
    else:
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
        soonest = next((j for j in range(i + 1, len(args)) if plain[j] in (";", "+")), len(args))
        for end in (soonest, _exec_end(args, i + 1, exact=True)):  # a quoted `'\\;'` ends it, or is its argument
            command = args[i + 1 : end]
            run = raw_read._strip(command).words
            program = raw_read._command_name(run[0]) if run else ""
            if (name == "fd" or any("{}" in w for w in command)) and program not in _NAME_ONLY:
                return True
        i = soonest + 1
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
        elif verdict == VAULT_SCRIPT_RUN:
            out += [(o, where, KB_SOURCE) for o in kb]
        elif verdict is not None:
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
        if how in ("deny", BUILT_COMMAND, SQLITE_UNCHECKED):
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


# The options of each judged program whose value is only ever a pattern (never another option).
_PATTERN_OPTIONS = {
    "rg": ("-e", "--regexp"),
    "ugrep": ("-e", "--regexp"),
    "ack": ("--match",),
}
# Long options these programs read a value from, none of which runs anything (review of #1036, round 10). After
# `--name=` a glob, a brace list or a quoted expansion only makes words that start with the same `--name=`, so the
# word stays that option (`grep -r --include=*.md x docs`); an unquoted `$` may split it.
_GREP_VALUES = ("--include", "--exclude", "--exclude-dir", "--exclude-from", "--include-dir", "--include-from")
_GLOB_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "grep": frozenset(_GREP_VALUES + ("--label", "--color", "--colour", "--binary-files", "--max-count")),
    "ugrep": frozenset(_GREP_VALUES + ("--glob", "--iglob", "--label", "--color", "--colour", "--max-count")),
    "rg": frozenset(
        ("--glob", "--iglob", "--type", "--type-not", "--type-add", "--type-clear", "--ignore-file", "--max-depth")
        + ("--max-count", "--max-filesize", "--sort", "--sortr", "--color", "--colors", "--encoding", "--replace")
    ),
    "ag": frozenset(("--ignore", "--ignore-dir", "--file-search-regex", "--depth", "--max-count")),
    "ack": frozenset(("--type", "--ignore-dir", "--ignore-file", "--type-add", "--type-set", "--max-count")),
}


def _loop_only(name: str) -> bool:
    """Whether ``name`` is only ever one ``for`` loop's variable in this command (``for f in docs/*.md``), so its
    values are that loop's words: past the loop's own header the name is only read (``$f``, ``${f}``), and appears
    nowhere else, however it might be set: ``f=``, ``read f``, ``printf -vf``, ``${f::=…}``, ``(( f = … ))``, another
    loop. Failing closed, a word or path holding it as a whole word counts too (review of #1036, round 6)."""
    n = re.escape(name)
    header = re.compile(rf"(?:^|(?<=[\s;&|({{]))(?:for|select)\s+{n}\s+in\b.*?(?:;|\n)\s*do\b", re.S)
    texts = _STATE["texts"]
    if not any(header.search(t) for t in texts) or any(len(header.findall(t)) > 1 for t in texts):
        return False
    read = re.compile(rf"\$(?:{n}|\{{{n}\}})(?!\w)")
    named = re.compile(rf"(?<![A-Za-z0-9_]){n}(?![A-Za-z0-9_])|(?<![\w-])-[A-Za-z]+{n}(?![A-Za-z0-9_])")
    return not any(named.search(read.sub("", header.sub(" ", t))) for t in texts)


# A word's skeleton (:func:`_skeletons`): what each character of it is to the shell. A quoted or escaped character
# is itself if it is a letter, a digit or one of `_./=,:+@%-`, else `q`; a quoted expansion that stays one word
# (`"$x"`, `"${x}"`, `"$(…)"`, a backquote, an escaped `$'…'`) is `_ONE_WORD`; an unquoted one stays as written.
_ONE_WORD = ""
_QUOTED_KEEP = re.compile(r"[A-Za-z0-9_./=,:+@%-]")
# What can make a word into words the walk doesn't read as written: an unquoted `$` or backquote (split, glob), a
# quoted expansion, a brace with something in it (a list, a range, zsh's BRACE_CCL `{-}`), `~`, glob characters, and
# zsh's EXTENDED_GLOB and KSH_GLOB ones (`^x`, `x#`, `(a|b)`, `!(x)`), whatever options the command may set.
_SPECIAL = re.compile(rf"[$`{_ONE_WORD}~*?\[^#(|<]|\{{(?!\}})")
# A glob that can't expand to a word starting with `-`: its first character a plain one (`docs/*.md`, not `*.md`).
_SAFE_START = re.compile(r"[A-Za-z0-9_./]")
# HOME named anywhere in the command, however it is set (`HOME=…`, `export HOME`, `read HOME`, `${HOME::=…}`).
_HOME_NAMED = re.compile(r"(?<![A-Za-z0-9_])HOME(?![A-Za-z0-9_])")
# A plain read of HOME, which sets nothing (`${HOME::=…}`, `$HOME[1]` and `${HOME:s/…/}` are not one).
_HOME_READ = re.compile(r"\$(?:HOME|\{HOME\})(?![\w\[:])")


def _quoted_char(c: str) -> str:
    return c if _QUOTED_KEEP.fullmatch(c) else "q"


def _double_skeleton(inner: str) -> str:
    """The skeleton of a double-quoted string's text: an expansion in it is one word, but for `"$@"`, a subscript
    or a flag that may make several (`"${a[@]}"`, `"$a[@]"`, `"${(f)x}"`), written `$`."""
    out: list[str] = []
    i, n = 0, len(inner)
    while i < n:
        c = inner[i]
        if c == "\\" and i + 1 < n and inner[i + 1] in '$`"\\\n':
            out.append(_quoted_char(inner[i + 1]))
            i += 2
        elif c == "`":
            close = inner.find("`", i + 1)
            out.append(_ONE_WORD)
            i = n if close < 0 else close + 1
        elif c == "$" and i + 1 < n and inner[i + 1] in "({":
            close = _closing(inner, i + 1)
            body = inner[i + 2 : close - 1]
            plain = inner[i + 1] == "(" or re.fullmatch(r"[A-Za-z_]\w*|[0-9#?$!*-]", body)
            out.append(_ONE_WORD if plain else "$")
            i = close
        elif c == "$" and (m := re.match(r"[A-Za-z_]\w*|[0-9#?$!*-]", inner[i + 1 :])):
            after = i + 1 + m.end()
            out.append("$" if inner[after : after + 1] == "[" else _ONE_WORD)  # zsh's `"$a[@]"` splits
            i = after
        elif c == "$" and inner[i + 1 : i + 2] == "@":
            out.append("$")  # `"$@"`: a word each
            i += 2
        else:
            out.append(_quoted_char(c))
            i += 1
    return "".join(out)


def _skeleton_text(segment: str) -> str:
    """``segment`` with each quoted string and escaped character written as its skeleton, single-quoted, so that it
    splits into the same words as ``segment`` (:func:`_skeletons`)."""
    out: list[str] = []
    at = 0
    for a, b in _quoted_spans(segment):
        plain = segment[at:a]
        ansi = segment[a] == "'" and plain.endswith("$") and not plain.endswith("\\$")
        if ansi:
            plain = plain[:-1]
        out.append(re.sub(r"\\(.)", lambda m: "'" + _quoted_char(m[1]) + "'", plain, flags=re.S))
        inner = segment[a + 1 : b - 1]
        if ansi and "\\" in inner:
            skeleton = _ONE_WORD  # `$'\x2d-pre=bash'`: what it says is decoded later
        elif segment[a] == "'":
            skeleton = "".join(_quoted_char(c) for c in inner)
        else:
            skeleton = _double_skeleton(inner)
        out.append(f"'{skeleton}'")
        at = b
    out.append(re.sub(r"\\(.)", lambda m: "'" + _quoted_char(m[1]) + "'", segment[at:], flags=re.S))
    return "".join(out)


def _skeletons(segment: str) -> dict[str, str]:
    """Each of ``segment``'s words (as the checks spell them) mapped to its skeleton: what each of its characters is
    to the shell (see _ONE_WORD). A word spelled the same way with another skeleton elsewhere in the segment is left
    out, and so is every word when the two don't split alike: such a word is judged as if nothing in it were quoted."""
    from scout.kb import raw_read

    plain = _tokens(_redirects(_shield_quoted(segment))[0])
    skeleton = _tokens(_redirects(_skeleton_text(segment))[0])
    if len(plain) != len(skeleton):
        return {}
    seen: dict[str, set[str]] = {}
    for one, other in zip(plain, skeleton, strict=True):
        seen.setdefault(raw_read._unquoted(one), set()).add(other)
    return {one: next(iter(others)) for one, others in seen.items() if len(others) == 1}


def _note_quoting(segment: str, words: list[str]) -> None:
    """Note which of ``segment``'s ``words`` hold an expansion the shell may split or glob (``$E``, for the whole
    command), and which hold only others (``"$E"``, for this segment). A word that is both somewhere counts as the
    first: a runner's command is judged again with each of its words quoted (``timeout 5 python3 $E``)."""
    _STATE["quoted_words"] = set()
    if "$" not in segment and "`" not in segment:
        return
    plain = re.sub(r"\$\{(\w+)[:%#/=+-][^][{}()$`'\"@]*\}", r"${\1}", segment)  # `"${E%x}"` is one word, as `"$E"` is
    skeleton = _tokens(_redirects(_skeleton_text(plain))[0])
    if len(skeleton) != len(words):
        return
    split = {word for word, one in zip(words, skeleton, strict=True) if re.search(r"[$`]", one)}
    _STATE["split_words"] |= split
    _STATE["quoted_words"] = set(words) - _STATE["split_words"]


def _starts_plain(skeleton: str) -> bool:
    """Whether every word the shell may make of a word with this skeleton is one that can't start as an option does:
    no unquoted `$` or backquote (bash splits it), and if anything in it may expand (:data:`_SPECIAL`), the text
    before it is there and doesn't start with `-` (`docs/*.md`, `x{1..3}`, `"docs/$X"`), or it starts with a brace
    list or range :func:`_braces_safe` passes (`{docs,notes}/*.md`). zsh reads `^#…` as a bad pattern or as text.
    An unquoted `(` anywhere is refused (review of #1036, round 12): zsh's glob qualifiers add or rewrite words
    (`docs/a.md(P:--pre=bash:)`, `docs/a.md(:t:s/a.md/--pre=bash/)`, `(+f)` runs a function), as do KSH_GLOB groups."""
    if "$" in skeleton or "`" in skeleton or "(" in skeleton:
        return False
    m = _SPECIAL.search(skeleton)
    if m is None:
        return True
    at = m.start()
    if skeleton[at] == "#":
        at -= 1  # `a#` may be no `a` at all (EXTENDED_GLOB)
    if at > 0:
        return skeleton[0] != "-"
    if skeleton.startswith("^#"):
        return True
    return skeleton.startswith("{") and _braces_safe(skeleton)


def _loop_values_safe(values: list[str]) -> bool:
    """Whether a loop variable's ``values`` (as :func:`_substitute` gives them) can't hand a program a word starting
    with ``-`` once double-quoted: each is judged as an unquoted word would be (:func:`_starts_plain`), so a glob
    must start with a plain character (``docs/*.md``, ``./*.md``), with no glob group or qualifier
    (:func:`_mark_paren_words`). A command's output (a placeholder) never: a name that holds a blank splits into
    words in both shells (``docs/x --pre=bash.md``)."""
    return all(_starts_plain(v) and v not in _STATE["paren_words"] for v in values)


def _braces_safe(word: str) -> bool:
    """Whether a word that starts with a brace list, range or zsh BRACE_CCL class expands only to words that start
    with a plain character: a list every branch of which does (``{docs,notes}/*.md``), a range between letters or
    digits (``{1..3}``), or a class of plain characters (``{ab}``). ``{--pre=bash,x}``, ``{,--pre=bash}``,
    ``{-1..3}``, ``{-}`` and a nested list are not."""
    match = re.match(r"\{([^{}]*)\}", word)
    if match is None:  # a nested list: refused
        return False
    if "," not in match[1] and ".." not in match[1]:
        return re.fullmatch(r"[A-Za-z0-9_./]+", match[1]) is not None  # a BRACE_CCL class, a character each
    if ".." in match[1]:
        ends = match[1].split("..")
        return len(ends) in (2, 3) and all(re.fullmatch(r"[A-Za-z0-9]+", end) for end in ends[:2])
    return all(_SAFE_START.match(branch) for branch in match[1].split(","))


def _loop_word(arg: str, skeleton: str, segment: str) -> bool:
    """Whether ``arg`` is exactly a ``for`` loop's own variable, set by nothing else in the command
    (:func:`_loop_only`), over words none of which can become an option: double-quoted (``"$f"``, ``"${f}"``), or
    unquoted when every value is a literal word with no space or glob character and the command never names IFS
    (``for f in docs/a.md docs/b.md; do grep -c x $f; done``: nothing there splits or matches files)."""
    bare = re.fullmatch(r"\$(\w+)|\$\{(\w+)\}", arg)
    if bare is None:
        return False
    name = bare[1] or bare[2]
    values = _STATE["vars"].get(name) or ["$__scout_subst__"]
    if skeleton == arg:
        if _ifs_changed(tuple(_STATE["texts"])) or any(re.search(r"[\s*?\[]", value) for value in values):
            return False
    elif skeleton != _ONE_WORD or f'"{arg}"' not in segment:
        return False
    return _loop_only(name) and _loop_values_safe(values)


# A variable the command sets to a plain literal (review of #1036, round 9): `F=docs/a.md; grep -n x "$F"`. Judged
# on the walk's words, never a regex over the text alone. The walk's own values (`_STATE["vars"]`) don't follow
# control flow (an assignment in a subshell, an `if`, a loop, a function or a `bash -c` body counts as set), so they
# aren't used.
# Names the shell or a command sets on its own, without an assignment the gate reads.
_LITERAL_IMPLICIT = frozenset(
    ("OPTARG", "OPTIND", "REPLY", "reply", "MATCH", "MBEGIN", "MEND", "match", "mbegin", "mend", "BASH_REMATCH")
    + ("_", "PWD", "OLDPWD", "IFS", "HOME", "argv", "MAPFILE", "COPROC", "CDPATH")
)
# Commands that set a variable they name, other than by `NAME=value`.
_LITERAL_SETTERS = _STRICT_SETTERS | {
    "read",
    "getopts",
    "vared",
    "mapfile",
    "readarray",
    "declare",
    "typeset",
    "local",
    "export",
    "readonly",
    "integer",
    "float",
    "private",
    "for",
    "foreach",
    "select",
    "let",
    "zformat",
    "strftime",
    "getln",
    "stat",
    "compadd",
    "zle",
    "unset",
}
# Setters only with an option: `printf -v X`, `print -v X`, `set -A X`.
_LITERAL_OPTION_SETTERS = {"printf": "v", "print": "v", "set": "A"}
_LITERAL_DECLARERS = frozenset(("declare", "typeset", "local", "export", "readonly", "integer", "float", "private"))
# Commands that run text the gate reads as a string, or change what later words mean: any one refuses all trust.
_LITERAL_DYNAMIC = frozenset(
    ("eval", "source", ".", "alias", "trap", "emulate", "fc", "r", "autoload", "zmodload", "enable", "disable")
    + ("zstyle", "functions", "coproc", "nameref", "parallel")
)
# A shell anywhere in the command: its `-c` text sees the environment, not this shell's variables.
_LITERAL_SHELLS = frozenset(
    ("sh", "bash", "zsh", "dash", "ksh", "mksh", "yash", "fish", "csh", "tcsh", "ash", "rbash", "busybox", "toybox")
)
_LITERAL_PREFIXES = frozenset(("builtin", "command", "exec", "noglob", "nocorrect", "nohup", "time", "-"))
_LITERAL_LEAD = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_LITERAL_NAMED = re.compile(r"(?<![$\w{])[A-Za-z_]\w*")
# zsh syntax :func:`_literal_commands` doesn't split into commands (review of #1036, round 12): `repeat 1 do read X;
# done`, `foreach`, `{ … } always { … }`. Any of them refuses all trust, and so does a keyword or brace inside a
# command's words (`if [[ … ]] { read X }`, `while … { … }`, `for x (…) cmd`), rather than modelling each form.
_LITERAL_UNMODELLED = frozenset(("repeat", "foreach", "always"))
# A word that opens a body: inside a command's words, a body the scanner merged into it (a closer like `done` may be
# an argument: `grep -c done "$F"`).
_LITERAL_BODY = frozenset(("{", "}", "do", "then", "elif", "else"))
# Names the shell manages itself (it may change them between commands, or keep them dynamic after an assignment:
# bash's `BASH_COMMAND`), and zsh's names tied to another (`path=…` sets PATH).
_LITERAL_MANAGED = re.compile(
    r"(?:BASH|COMP|READLINE|ZSH|TRY_BLOCK|HIST)_\w+|BASH|BASHPID|FUNCNAME|PPID|UID|EUID|GID|EGID|USERNAME|GROUPS"
    r"|PIPESTATUS|LINENO|RANDOM|SRANDOM|SECONDS|EPOCHSECONDS|EPOCHREALTIME|SHLVL|HOSTNAME|HOSTTYPE|OSTYPE|MACHTYPE"
    r"|HISTCMD|ERRNO|ARGC|COLUMNS|LINES|TTYIDLE|DIRSTACK|SHELLOPTS|BASHOPTS|status|pipestatus|signals|epochtime"
    r"|funcstack|funcfiletrace|funcsourcetrace|functrace|zsh_eval_context|zsh_scheduled_events|options|parameters"
    r"|commands|functions|dis_\w+|builtins|reswords|aliases|galiases|saliases|modules|dirstack|history|historywords"
    r"|jobdirs|jobstates|jobtexts|nameddirs|userdirs|usergroups|widgets|keymaps|termcap|terminfo|errnos|sysparams"
    r"|mapfile|langinfo|patchars|(?:PATH|CDPATH|FPATH|MANPATH|MODULE_PATH|MAILPATH|PSVAR|FIGNORE)"
    r"|(?:path|cdpath|fpath|manpath|module_path|mailpath|psvar|fignore|WATCH|watch)"
)
# A variable the command reads or sets (`$x`, `${x}`, `x=…`, `x[1]=…`, `(( x += 1 ))`, `x++`), for the names tied
# by case (:func:`_literal_value`).
_LITERAL_USED = re.compile(
    r"\$\{?[#!]?(?P<read>[A-Za-z_]\w*)"
    r"|(?<![\w$])(?P<set>[A-Za-z_]\w*)(?:\[[^\]]*\])?\s*(?:\*\*|<<|>>|::|[-+*/%&|^:?])?=(?!=)"
    r"|(?<![\w$])(?P<post>[A-Za-z_]\w*)(?:\+\+|--)|(?:\+\+|--)(?P<pre>[A-Za-z_]\w*)"
)


def _literal_commands(text: str) -> list[tuple[int, int, str, str, list[str]]] | None:
    """``text``'s simple commands as ``(start, depth, before, after, words)``: where the first word starts, how many
    compound commands enclose it, the operators before and after it (``&&`` and ``||`` whole), and its words with
    keywords, ``<``/``>`` and their targets left out. None when the nesting doesn't balance (`case`'s ``a)``), or
    the text holds syntax this doesn't split (:data:`_LITERAL_UNMODELLED`)."""
    out: list[tuple[int, int, str, str, list[str]]] = []
    pieces = _shell_words(text)
    depth, before, start, skip = 0, ";", 0, False
    words: list[str] = []
    i = 0
    while i < len(pieces):
        at, word = pieces[i]
        i += 1
        if word in _LITERAL_UNMODELLED or (words and word in _LITERAL_BODY):
            return None  # zsh syntax the scanner doesn't split (see _LITERAL_UNMODELLED)
        if word in ("<", ">"):
            # An fd number or `{name}` written against it is the redirection's (`2>/dev/null read X`, `0<<<x read
            # X`, `{fd}>x`), never the command's name (review of #1036, round 13).
            glued = pieces[i - 2] if i >= 2 else (-1, "")
            if (
                words
                and words[-1] == glued[1]
                and glued[0] + len(glued[1]) == at
                and re.fullmatch(r"\d+|\{\w+\}", glued[1])
            ):
                words.pop()
            skip = True
            continue
        if skip:
            if word in ("&", "|"):  # `>&2`, `<&0`, `>|x`: the target comes next
                continue
            skip = False
            if word != "(":  # `<(…)`, `>(…)`: a process substitution, its commands nested
                continue
        if word in (";", "&", "|", "(", ")", "\n"):
            if word in ("&", "|") and i < len(pieces) and pieces[i][1] == word:
                word += word
                i += 1
            if words:
                out.append((start, depth, before, word, words))
                words = []
            depth += (word == "(") - (word == ")")
            before = word
        elif not words and (word in _OPENERS or word in _CLOSERS or word in _COMPOUND_WORDS):
            depth += (word in _OPENERS or word == "{") - (word in _CLOSERS or word == "}")
            if word in ("for", "foreach", "select"):  # kept as a command: it sets the name after it
                start, words = at, [word]
        else:
            if not words:
                start = at
            words.append(word)
        if depth < 0:
            return None
    if words:
        out.append((start, depth, before, "", words))
    return out if depth == 0 else None


def _literal_facts(texts: tuple[str, ...]) -> tuple[bool, frozenset[str], dict[str, list[tuple[int, str]]]]:
    """What :func:`_literal_value` needs from the command's texts: whether anything refuses all trust, the names a
    setter names, and each plain top-level assignment in the outermost text (its start and unquoted value)."""
    from scout.kb import raw_read

    named: set[str] = set()
    plain: dict[str, list[tuple[int, str]]] = {}
    if not texts or "${(P)" in "".join(texts):
        return True, frozenset(), plain
    for index, text in enumerate(texts):
        commands = _literal_commands(text)
        if commands is None:
            return True, frozenset(), plain
        for start, depth, before, after, words in commands:
            unquoted = [raw_read._unquoted(word) for word in words]
            if any(word.rsplit("/", 1)[-1] in _LITERAL_SHELLS for word in unquoted):
                return True, frozenset(), plain
            first = next((n for n, word in enumerate(words) if not _ASSIGN_WORD.match(word)), len(words))
            while first < len(words) and unquoted[first] in _LITERAL_PREFIXES:
                first += 1
            if first == len(words):  # assignments alone: `F=docs/a.md`
                for word in words:
                    name, _, value = word.partition("=")
                    if (
                        index == 0
                        and depth == 0
                        and before in (";", "\n")
                        and after in ("", ";", "\n", "&&", "||")
                        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                        and not re.search(r"[$`(\s]", value)
                    ):
                        plain.setdefault(name, []).append((start, raw_read._unquoted(value)))
                continue
            if re.search(r"[$`]", words[first]) or unquoted[first] in _LITERAL_DYNAMIC:
                return True, frozenset(), plain  # `$z read X`, `"$(echo read)" X`, `eval …`
            program, args, raw_args = unquoted[first], unquoted[first + 1 :], words[first + 1 :]
            option = _LITERAL_OPTION_SETTERS.get(program)
            if option is not None:
                if not any(re.fullmatch(rf"[-+]\w*{option}\w*", arg) for arg in args):
                    continue
            elif program not in _LITERAL_SETTERS:
                continue
            if program in _LITERAL_DECLARERS:
                if any(re.fullmatch(r"[-+]\w*n\w*", arg) for arg in args):
                    return True, frozenset(), plain  # `declare -n R=X`: R names X
                dynamic = any(re.search(r"[$`]", raw.partition("=")[0]) for raw in raw_args)
            else:
                dynamic = any(re.search(r"[$`]", raw) for raw in raw_args)
            if dynamic:
                return True, frozenset(), plain  # `read "$v"`, `printf -v "$n"`, `declare "$n=…"`
            # an option is read from its third character on: `printf -vX` names X, `set -A` nothing
            named.update(
                m[0]
                for arg in args
                for m in _LITERAL_NAMED.finditer(arg[2:] if arg[:1] in "-+" else arg.partition("=")[0] or arg)
            )
            named.update(m[0] for arg in args if program in ("let", "zparseopts") for m in _LITERAL_NAMED.finditer(arg))
    return False, frozenset(named), plain


# Builtins after which a prefix assignment may stay set (POSIX's special builtins).
_LITERAL_SPECIAL = frozenset(
    (":", ".", "break", "continue", "eval", "exec", "exit", "export", "readonly", "return", "set", "shift")
    + ("source", "times", "trap", "unset")
)


def _ifs_changed(texts: tuple[str, ...]) -> bool:
    """Whether the command may change IFS for a later word: it names IFS anywhere other than in ``IFS=…`` before an
    ordinary command's name (``while IFS= read -r l``, which sets it for that command alone)."""
    from scout.kb import raw_read

    for text in texts:
        found = len(re.findall(r"(?<![A-Za-z0-9_])IFS(?![A-Za-z0-9_])", text))
        commands = _literal_commands(text) if found else []
        if commands is None:
            return True
        prefixed = 0
        for _start, _depth, _before, _after, words in commands:
            first = next((n for n, word in enumerate(words) if not _ASSIGN_WORD.match(word)), len(words))
            if first < len(words) and raw_read._unquoted(words[first]) not in _LITERAL_SPECIAL:
                prefixed += sum(word.startswith("IFS=") and "IFS" not in word[4:] for word in words[:first])
        if found != prefixed:
            return True
    return False


def _literal_value(name: str, segment: str) -> bool:
    """Whether every value the variable ``name`` can hold where ``segment`` runs is a plain literal no word can turn
    into an option: each assignment to it is ``NAME=literal`` (quotes removed, no expansion, no whitespace, passing
    :func:`_starts_plain`), on its own at the top of the command after ``;`` or a newline (never in a subshell, a
    loop, a function, an ``if`` or after ``&&``), the first before ``segment``; no command sets it another way (a
    setter that names it, ``(( X = … ))``, ``${X:=…}``, ``X+=``, ``X[…]=``, ``${(P)…}``); no command is dynamic
    (``$z``, ``eval``, ``source``, ``alias``, a shell's ``-c``); and the shell never sets it itself (``OPTARG``,
    ``REPLY``, ``MATCH``, ``PWD``, ``IFS``, ``HOME``, a protected name, ``BASH_COMMAND``, ``RANDOM``, zsh's
    ``path``: :data:`_LITERAL_MANAGED`)."""
    texts = tuple(_STATE["texts"])
    if name in _LITERAL_IMPLICIT or name in _INPUT_NAMES or _PROTECTED_WHOLE.fullmatch(name):
        return False
    if _LITERAL_MANAGED.fullmatch(name):
        return False
    blocked, named, plain = _literal_facts(texts)
    if _SHELL_READ_NAME.fullmatch(name) or _ifs_changed(texts):
        return False
    assignments = plain.get(name, [])
    if blocked or name in named or not assignments:
        return False
    # A name that differs only by case may be tied to it (`typeset -T X x`, zsh's `WATCH`/`watch`): one the command
    # reads, sets or names refuses trust in both (review of #1036, round 13).
    used = named | {next(n for n in m.groups() if n) for t in texts for m in _LITERAL_USED.finditer(t)}
    if any(other != name and other.lower() == name.lower() for other in used):
        return False
    if any(value.startswith("-") or not _starts_plain(value) for _, value in assignments):  # no space: see above
        return False
    # Every other spelling of an assignment to it, quotes left in or taken out: `(( X = -1 ))`, `${X:=…}`, `X+=1`.
    sets = re.compile(
        rf"(?<![A-Za-z0-9_$]){name}(?:\[[^\]]*\])?\s*(?:\*\*|<<|>>|::|[-+*/%&|^:?])?=(?!=)"
        rf"|(?<![A-Za-z0-9_${{]){name}\s*(?:\+\+|--)|(?:\+\+|--)\s*{name}(?![A-Za-z0-9_])"
    )
    starts = {at for at, _ in assignments}
    stripped = [re.sub(r"[\"'\\]", "", text) for text in texts]
    if any(m.start() not in starts for m in sets.finditer(texts[0])) or any(sets.search(t) for t in texts[1:]):
        return False
    if len(sets.findall(stripped[0])) != len(assignments) or any(sets.search(t) for t in stripped[1:]):
        return False
    # The walk's copy of the command holds placeholders where it read an expansion already (`$__scout_subst__`,
    # `/dev/fd/63`); the text before the first is the command's own, and its first place in the command is no later
    # than the command's.
    before = re.split(r"\$__scout_|/dev/fd/", segment, maxsplit=1)[0]
    use = texts[0].find(before) if before.strip() else -1
    return use > min(starts)


def _literal_word(arg: str, skeleton: str, segment: str) -> bool:
    """Whether ``arg`` starts with a variable :func:`_literal_value` trusts and nothing after it can make the word an
    option: ``"$F"``, ``$F``, ``"$D/a.md"``, ``"$D"/a.md``, ``${D}/a.md``. After the name comes nothing, ``/`` or
    ``.`` (never zsh's ``:s/…/`` modifiers or a ``[…]`` subscript), and when unquoted no further expansion."""
    lead = _LITERAL_LEAD.match(arg)
    if lead is None:
        return False
    rest = arg[lead.end() :]
    if rest[:1] not in ("", "/", "."):
        return False
    if skeleton.startswith(_ONE_WORD):
        after = skeleton[1:]
    elif skeleton.startswith(lead[0]) and not re.search(r"[$`{]", rest):
        after = skeleton[lead.end() :]
    else:
        return False
    return _starts_plain("t" + after) and _literal_value(lead[1] or lead[2], segment)


def _unfollowed_word(words: list[str], segment: str) -> str | None:
    """The first of a search's or pager's arguments before ``--`` that the shell may make into a word starting with
    ``-`` the walk can't see, else None. Each must be a plain word (:func:`_starts_plain`): quoted text, a literal
    option (judged as it is), or a word whose expansion can't start with ``-`` (``docs/*.md``, ``"docs/$X"``,
    ``docs/{a,b}.md``). Two more pass: a pattern option's value, any quoted expansion (``rg -e "$p"``), and a
    ``for`` loop's own variable double-quoted (:func:`_loop_word`), and ``~``, ``~/…`` or a double-quoted
    ``"$HOME"/…`` in a command that never names HOME but to read it. Anything else, whatever the command set it to
    (``X=docs; rg x "$X"`` included), is refused: the walk can't follow every way a run can set a name, an option or
    a home directory (review of #1036, round 8)."""
    from scout.kb import file_runners

    name, _, args = file_runners._name(words) or ("", "", [])
    skeletons = _skeletons(segment)
    # it may set HOME, and `~/x` is anything: HOME named other than as a plain read (`"$HOME"`, `${HOME}`)
    home_named = any(_HOME_NAMED.search(_HOME_READ.sub("", text)) for text in _STATE["texts"])
    patterns = _PATTERN_OPTIONS.get(name, ())
    pattern_next = False
    for arg in args:
        if arg == "--":
            return None  # every word after it is an operand
        if arg in _STATE["paren_words"]:
            return f"{arg}, a word with an unquoted `(`: a glob group or qualifier"
        skeleton = skeletons.get(arg, arg)
        if pattern_next:
            pattern_next = False
            if "$" in skeleton or "`" in skeleton or not _starts_plain(skeleton.replace(_ONE_WORD, "q")):
                return arg
            continue
        if arg in patterns:
            pattern_next = True
            continue
        glued = next(
            (
                skeleton[len(option) + (option.startswith("--")) :]
                for option in patterns
                if skeleton.startswith(option + "=" if option.startswith("--") else option)
                and len(skeleton) > len(option)
            ),
            None,
        )
        if glued is not None:
            if "$" in glued or "`" in glued or not _starts_plain(glued.replace(_ONE_WORD, "q")):
                return arg
            continue
        valued = re.match(r"--[a-z][a-z0-9-]*(?==)", skeleton)
        if valued and valued[0] in _GLOB_VALUE_OPTIONS.get(name, ()) and not re.search(r"[$`]", skeleton):
            continue  # `--include=*.md`: every word it makes starts `--include=`
        if re.match(r"~(?:/|$)", skeleton) and not home_named:
            skeleton = "/" + skeleton[1:]  # `~/repo`: the home directory the run started with, an absolute path
        elif skeleton[:1] == _ONE_WORD and arg in ("$HOME" + skeleton[1:], "${HOME}" + skeleton[1:]) and not home_named:
            skeleton = "/" + skeleton[1:]  # `"$HOME"/repo`, `"${HOME}/repo"`, `"$HOME"x`: quoted, so it doesn't split
        if not _starts_plain(skeleton) and not _loop_word(arg, skeleton, segment):
            if not _literal_word(arg, skeleton, segment):
                return arg
    return None


def _file_runner_form(words: list[str], cwd: str | None, depth: int, segment: str = "") -> str | None:
    """:data:`scout.kb.file_runners.RUNS_FILES` for a search or a pager that hands the files it reads to a program
    the gate can't read (``rg --pre bash``, ``MANPAGER=bash man``), judged with the values this command gave its
    variables put in (``X=--pre=bash; rg $X x docs``), each split as the shell splits it. A ``--pre`` that names a
    script is judged as that script's run on what rg searches."""
    from scout.kb import file_runners

    if file_runners.program(words) is not None:
        reader = file_runners.reads_env(words)
        if reader is not None and _STATE.get("sourced"):
            # `. ./env; man ls`, `source .venv/bin/activate && rg …`: the file may set MANPAGER, LESSOPEN or
            # RIPGREP_CONFIG_PATH, which the gate never reads (_after_segment marks a `.`/`source` run before).
            return f"{file_runners.RUNS_FILES} ({reader} after a sourced file)"
        if reader is not None and _STATE["env_reader"] is None:
            _STATE["env_reader"] = reader  # a source after it may still run first: a loop's next pass, a trap
        unfollowed = _unfollowed_word(words, segment)
        if unfollowed is not None:
            return f"{file_runners.RUNS_FILES} (a word the gate can't follow: {unfollowed})"
    # Each word's possible values, each value the words it splits into, in order (`X='--pre bash'; rg $X` is
    # `rg --pre bash`, never `rg --pre` or `rg bash`).
    choices = [[(w,)] if (s := _substitute(w)) == [w] else [tuple(one.split()) or ("",) for one in s] for w in words]
    choices = [[tuple(_unshield(w) for w in value) for value in c] for c in choices]
    texts = [_ansi_c(t) for t in _STATE["texts"]]
    variants = list(itertools.islice(itertools.product(*choices), MAX_CHECKED_PATHS + 1))
    if len(variants) > MAX_CHECKED_PATHS:
        # More ways to read it than are checked: refused when any word may be the program judged.
        every = [w for c in choices for value in c for w in value]
        if file_runners.runs_files_form(every, texts) != (None, []):
            return f"{file_runners.RUNS_FILES} (more values than are checked)"
        variants = variants[:MAX_CHECKED_PATHS]
    for variant in variants:
        form, scripts = file_runners.runs_files_form([w for value in variant for w in value], texts)
        if form is not None:
            return form
        for script in scripts:
            program = shlex.join(script)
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


# How a reader takes a path it's handed: "file" opens files (a folder only prints an error), "folder" also reads a
# folder (``ls``, ``grep -r``), "covers" reads every file below it (the root an xargs lister lists). "dest" is no
# read: it asks whether a copy's target is in the KB (KB_READ), and a path the gate can't work out is not.
KB_READ_HOW = (
    "file", "folder", "covers", "dest", KB_EDIT, SCRIPT, SCRIPT_PLAIN, SCRIPT_AFTER, SCRIPT_OPERAND, BUILT_COMMAND,
    TREE, ARCHIVE, IS_DIR, SCRIPT_TEXT, MODULE, KB_SOURCE,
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
        # Again once a value is put in: zsh expands `o=~-` as it assigns it (review of #1046, round 3).
        for one in map(_tilde_dirs, _substitute(_tilde_dirs(alt))):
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
            given = one
            if not one.startswith(("/", "~", "$")):
                one = where + one
            planted = how not in (TREE, ARCHIVE, IS_DIR, "dest")
            if planted and _below_planted(one, whole=whole or how in ("covers", MOVED)):
                return KB_READ  # below a folder this command filled with what the gate couldn't look through
            path = _put_pwd(one, where, oldpwd)
            if how != "cwd":  # the KB's rule speaks first: a folder above the vault often holds the secrets too
                found = _KB_READ(path, {"recursive": "folder", MOVED: "covers"}.get(how, how))
                if found is None and how in _TAIL_KINDS:
                    tail = _unplaced_tail(given, path, where)
                    found = None if tail is None else _KB_READ(f"{_TAIL_KINDS[how]}\0{tail}", KB_TAIL)
                if found is not None:
                    return found
            if (how in _SECRET_COVERS or how == "file") and _SECRET is not None:
                # `grep -r x ~`: a folder that holds the secrets. And a file a program reads that the command
                # doesn't spell as a word of its own: a sender's (`curl -F f=@~/.ssh/id_rsa`, `gh api -F f=@x`,
                # `curl --data-urlencode k@x`), a copy's source, an interpreter's open().
                found = _SECRET(path, how in _SECRET_COVERS)
                if found is not None:
                    return found
            elif how == "file" and _SECRET is not None:
                # A file a reader's model finds inside a word (`curl -F f=@F`, `dd if=F`, sqlite3's
                # `readfile('F')`): _secret_read only sees whole words (#911 review, B1).
                found = _SECRET(path, False)
                if found is not None:
                    return found
    return None


# The reads _judge_read asks KB_TAIL about, as the kind of path each takes: a "file" reader opens files, a
# "folder" reader a KB folder too, and a "covers" one a folder above the KB as well.
_TAIL_KINDS = {
    "file": "file", SCRIPT: "file", SCRIPT_PLAIN: "file", SCRIPT_AFTER: "file", UNMODELLED: "folder",
    "folder": "folder", "recursive": "folder", "covers": "covers", MOVED: "covers",
}  # fmt: skip
# `$PWD` and `$OLDPWD` (`~+`, `~-` after _tilde_dirs) in front of a word: the folder, as a relative word's is.
_FOLDER_VAR = re.compile(r"\$(?:\{(?:PWD|OLDPWD)\}|(?:PWD|OLDPWD|__scout_stack__)(?!\w))")


# What may carry the caller's $OLDPWD, a stack entry or a folder a `cd` found, in forms the gate doesn't follow
# (`$OLDPWD[1,-1]`, `~-` as an argument, `$dirstack[1]`, `${(P)n}`, `$(cd -; pwd)`): when the command has one, a
# read whose first part is any variable is one from a folder the gate can't place (review of #1046, round 3).
_OLDPWD_CARRIER = re.compile(
    r"OLDPWD|~[+-]?[0-9]|~-|\b(?:dirstack|DIRSTACK)\b|\$\{\([^)]{0,40}P|\$\([^)]{0,400}\bcd\b|`[^`]{0,400}\bcd\b"
)
# A variable in front of a read word (_unplaced_tail, when the command has an _OLDPWD_CARRIER), but those the gate
# puts in as fixed folders.
_FIXED_FOLDER_VARS = frozenset({"HOME", "TMPDIR", "SCOUT_DATA_DIR"})
_ANY_FOLDER_HEAD = re.compile(r"\$(?:\{[^}]*\}|\w+(?:\[[^\]]*\])?|[0-9@*#])")
# zsh's named folders set in the command (`hash -d k=…`, `nameddirs[k]=…`): `~k/x` is a folder the gate can't place.
_NAMED_DIRS = re.compile(r"(?:^|[;&|\n({]\s*)hash\s[^;&|\n]{0,200}?(?<!\S)-\w*d|\bnameddirs\b")


def _unplaced_tail(given: str, path: str, where: str) -> str | None:
    """What a read from a folder the gate can't place names past the last part it can't work out, when the part
    it can't work out is the folder's (``where``, or ``$PWD``/``$OLDPWD`` in front of ``given``) and the rest of
    the word is plain: ``cd "$x/knowledge-base" && cat projects/n.md`` names ``knowledge-base/projects/n.md``.
    Its ``.`` steps are dropped and its ``..`` steps taken; one past its start climbs above a folder the gate
    can't place, which is still one. None when there is none, or nothing past it."""
    if any(m in where for m in (MATCH, MATCH_FOLDER, MATCH_NAME)):
        return None  # a find's match, which the gate puts in itself
    head = _FOLDER_VAR.match(given)
    if head is None and _STATE["carries_oldpwd"]:
        head = _ANY_FOLDER_HEAD.match(given)  # `export o=$OLDPWD[1,-1]; sh -c 'cat $o/x'`, `"$1"` given `~-`
        if head is not None and re.sub(r"[${}]", "", head[0]).split("[")[0] in _FIXED_FOLDER_VARS:
            head = None  # `$HOME/x`: a folder the gate knows, judged as it always was
    rest = given[head.end() :] if head is not None else given
    if (head is None and given.startswith(("/", "~", "$"))) or re.search(r"[$`]", rest):
        return None  # an absolute word, or one whose own part the gate can't work out: judged as it always was
    parts = path.split("/")
    unknown = [i for i, part in enumerate(parts) if re.search(r"[$`]", part)]
    if not unknown:
        return None
    tail: list[str] = []
    for part in parts[unknown[-1] + 1 :]:
        if part == "..":
            if tail:
                tail.pop()
        elif part not in ("", "."):
            tail.append(_unshield(part))
    return "/".join(tail) or None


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
# A command substitution a value hides until the shell evaluates the value again (a review of the agy runtime PR,
# 2026-12-11): arithmetic reads a variable's value as an expression and bash expands an array subscript in it, so
# `x='a[$(cat <KB glob>)]'; echo $((x))` runs a `cat` the gate read as quoted data. See :func:`_eval_sink`.
EVAL_SINK_FORM = "a value the shell evaluates again"
# An interactive bash or zsh fed commands on its input runs its prompts, PROMPT_COMMAND and zsh's hooks, none of
# which the gate reads (round 5 of #1017).
INTERACTIVE_FORM = "an interactive shell that reads commands from its input"
# The key in ``_STATE["hashed"]`` for a change to the whole command table (`commands=(…)`, `set -A commands`): every
# bare word may then be any file.
_ANY_WORD = "\0"
# The key in ``_STATE["hashed"]`` for an alias, a `functions` table entry or `enable -a`/`-f` (_record_hashed): no
# word, so the PATH check passes it by, but a name rebound all the same.
_REBOUND = "\0rebound"
# The shells' command tables: zsh's `commands` and bash's BASH_CMDS, each entry a name bound to a file.
_COMMAND_TABLE_NAMES = "commands|BASH_CMDS"
# Their tables of names besides those: each entry makes a name run text the gate never reads.
_NAME_TABLE_NAMES = "aliases|galiases|saliases|functions|BASH_ALIASES"
# An assignment to one of those tables through a parameter expansion: inside `${`, a table's name before `=`, `:=` or
# `::=`, whatever comes before the name. The walk drops a flag's parentheses and splits at its spaces
# (`${(AAs: :)commands::=…}` reaches it as `${AAs: :commands::=…`), so the name may follow letters: an odd read such
# as `${x:-mycommands=1}` is refused too: a flag's delimiter may be any character (`${(s_x_)commands…}` reaches it as
# `${s_x_commands…`), so not even `${num_commands:=0}` can be told apart. With a subscript (group ``key``), whose end
# can't be found (`${commands[\}\]]::=…}`, bash's `${BASH_CMDS["}]"]:=…}`), and which the walk splits at its blanks
# and at `;`, `|` or `&&` (`${commands[x y]::=…}`, `${commands[x;y]::=…}`), any `=` after its `[` in the rest of the
# text (_note_table_writes): `${commands[ls]}` and `${commands[rg]:-none}`, reads, are not, unless an `=` follows.
_TABLE_EXPANSION = re.compile(
    rf"\$\{{[^}}]*?(?P<name>{_COMMAND_TABLE_NAMES}|{_NAME_TABLE_NAMES})(?:(?P<key>\[)|:{{0,2}}=(?!=))"
)
# bash's `declare -n`/`typeset -n`/`local -n`, alone or among other flags (`-gn`, `-An`): a nameref, a second name
# for any variable, such as a table (`declare -n r=BASH_CMDS; r[x]=/bin/sh`, `declare -n r; r=BASH_CMDS`). A run
# never needs one. `export -n` is none: it unexports.
_NAMEREF_OPTION = re.compile(r"[-+][A-Za-z]*n")
# A word the shell fills in or makes several words of: an expansion, a glob, a brace list (`{-n,y}`, `{a..c}`). zsh's
# `(a|b)` groups are globs even without EXTENDED_GLOB, and `^`, `~` and `#` with it: `export ali^z` names a file
# `aliases[x]=sh` where there is one, and binds that alias.
_FILLED_IN = re.compile(r"[$`*?(^~#]|\[.|\{[^{}]*(?:,|\.\.)")
# A written word the shell reads as an assignment: an unquoted ASCII name before the `=`. Its value then stays one word
# after a bare declaration, whatever fills it in (_unsplit_declaration). Not `h[k]=$v`: the HOME check refuses it.
_WRITTEN_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
# One double-quoted string whose only expansions are a plain `$NAME`, `${NAME}`, `$1` or `${NAME:-text}` (`-`, `=`, `+`
# or `?`, with or without the `:`) with plain text, which quotes keep whole: `"FOO=$HOME/x"`, `"FOO=${BAR:-x}"`, not
# `"y=$@"`, `"y=$a[@]"`, `"y=${a[@]}"` or `"y=${(f)v}"`.
_WRITTEN_STRING = re.compile(
    r'"[A-Za-z_][A-Za-z0-9_]*=(?:\\.|[^"\\$`]|\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]|'
    r'\{[A-Za-z_][A-Za-z0-9_]*(?::?[-=+?][^"\\$`{}]*)?\})(?![\w\[]))*"',
    re.DOTALL,
)
# What quotes or a backslash keep literal in a written word.
_WRITTEN_LITERAL = re.compile(r"""\\.|'[^']*'|"[^"$`\\]*\"""", re.DOTALL)
# zsh options that split a word the shell fills in, in a command's text folded to lower case without underscores.
_WORD_SPLITTING = re.compile(r"shwordsplit|\bemulate\b")
# The builtins _record_hashed reads binding arguments of.
_NAME_BINDERS = (*_DECLARERS, "hash", "enable", "disable", "alias")
# Builtins that fill a variable named in their arguments, the whole table where it is one (`zstat -H commands f`,
# `zselect -A commands`, `read -A aliases`), and a table's name among them, alone or glued to an option (`-Hcommands`).
_TABLE_SETTERS = {
    *_STRICT_SETTERS, "stat", "zsystem", "zgetattr", "zlistattr", "pcre_match", "ztie", "zcurses", "zsocket", "ztcp",
}  # fmt: skip
_TABLE_ARGUMENT = re.compile(rf"(?:[-+][A-Za-z]*)?(?:{_COMMAND_TABLE_NAMES}|{_NAME_TABLE_NAMES})")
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
# `${!a[@]}`, `${!a[*]}` and `${!pre@}` after `${!`: a list of an array's indices or of names, never a value read
# again (round 1 of #1017).
_INDEX_LIST = r"[A-Za-z_][A-Za-z0-9_]*(?:\[[@*]\]|[@*])\}"
# Where the shell reads a variable's value as arithmetic, so a value such as `PATH=1` assigns it: `((`, `$((`, `$[`,
# `let`, an array subscript, a substring's offset (`${x:n}`, not `${x:-…}`), zsh's padding flags, `[[ … -eq … ]]`,
# an integer or float variable, the builtins that take a number, and zsh's `(e)` flag (it runs a value's
# expansions). A printf numeric format is matched apart (:data:`_PRINTF_NUMERIC`).
_ARITH_CONTEXT = re.compile(
    rf"\(\(|\$\[|\$\{{!(?!{_INDEX_LIST})|[A-Za-z0-9_@*}}]\[|"
    r"\$\{[^}]*?:(?![-+=?:])|\$\{\([^)]*[lre]|(?:^|\s)-(?:eq|ne|lt|le|gt|ge)(?![\w-])"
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
# A grep pattern grep can't read as an option: after `-e` or `--` any literal word (_GREP_ANY: a double-quoted one
# may hold escapes, `"^- \[ \]"`, but no expansion); else one that doesn't start with `-`, quoted or not (`'-H'`).
_GREP_ANY = r"(?:'[^']*'|\"(?:[^\"$`\\]|\\.)*\"|[A-Za-z0-9_./~@%+,:=^][A-Za-z0-9_./~@%+,:=^-]*)"
_GREP_PATTERN = rf"(?:-e\s*{_GREP_ANY}|--\s+{_GREP_ANY}|(?!['\"]-){_GREP_ANY})"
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
    rf"|grep(?=(?:\s+-[civwxEFGhs]+)*?\s+-[A-Za-z]*c)(?:\s+-[civwxEFGhs]+)*\s+{_GREP_PATTERN}{_GREP_INPUT}"
    r"|nproc|id\s+-[ug])\s*"
)
# A pipeline that prints line numbers (#879 replay): `grep -n PAT FILE | cut -d: -f1` or `| awk -F: '{print $1}'`,
# with `head`/`tail -n K` before or after, `sort -n` or `uniq` after. grep's options are only those that keep each
# line `N:…` (round 5: no `-A`/`-B`/`-C`/`-NUM` context, `-H`, `-r`, `-Z`, `-z`, `-l`, `-c`, `--color`, `-P`); it
# reads its input or ONE literal file, after a `--` or not, so no file name leads a line. A `$NAME` or `"$NAME"`
# file (group `file`) counts only when the command sets NAME once, to a literal word, and never sets IFS
# (:func:`_arith_through_value`).
_HEAD_TAIL = r"(?:head|tail)(?:\s+(?:-n\s*\+?[0-9]+|-[0-9]+))?"
_LINE_NUMBER_OUTPUT = re.compile(
    r"\s*grep((?:\s+(?:-[nivwxEFGhsob]+|-m\s*[0-9]+|--color=never))*)"
    rf"\s+{_GREP_PATTERN}(?:\s+--)?"  # `--` before the file: what the file-runner check asks for (#1036)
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


# What a read of a text may mark the command with: each is marked again each time the read is asked (:func:`_once`).
_ONCE_FLAGS = ("unparsed", "capped", "unclosed", "differs")


def _once(read: Callable[..., Any], *given: Any, also: Any = None) -> Any:
    """``read(*given)``, kept for the command (``also``: what it depends on besides). These reads are asked about every
    text the walk has read at each command word, which a script judged many ways made most of the gate's time.
    A text reads differently as zsh and as bash (``_STATE["bash"]``: a script is judged in both within one command),
    and once bash's scan budget is spent (:func:`_close_at`), so each reading is kept apart. What a read marks the
    command with (:data:`_ONCE_FLAGS`: a ``$'…'`` the gate can't read, an end it can't place, a ``$(…)`` the two
    shells end apart) it marks each time it is asked, as a walk may have cleared one since."""
    key = (read, given, also, _STATE["bash"], _STATE["bash_scan"] > _MAX_BASH_SCAN)
    if key not in _STATE["text_reads"]:
        before = {flag: _STATE[flag] for flag in _ONCE_FLAGS}
        _STATE.update(dict.fromkeys(_ONCE_FLAGS, False))
        try:
            found = read(*given)
            _STATE["text_reads"][key] = (found, [flag for flag in _ONCE_FLAGS if _STATE[flag]])
        finally:
            _STATE.update({flag: before[flag] or _STATE[flag] for flag in _ONCE_FLAGS})
    found, marked = _STATE["text_reads"][key]
    _STATE.update(dict.fromkeys(marked, True))
    return found


def _names_grep(text: str) -> bool:
    return "GREP_OPTIONS" in re.sub(r"[\\'\"]", "", _ansi_c(text))


def _renames_programs(text: str) -> bool:
    return _RENAMES_PROGRAMS.search(text) is not None


def _names_grep_options(texts: list[str]) -> bool:
    """Whether a text names ``GREP_OPTIONS``, quotes and ``$'…'`` taken off (:func:`_redefined_producers`)."""
    return any(_once(_names_grep, text) for text in texts)


def _redefined_producers(texts: list[str], producers: frozenset[str] = _PRODUCERS) -> frozenset[str]:
    """The producers (:data:`_PRODUCERS`) the command defines as functions or aliases, in any text the walk read:
    all of them once it sources a file or aliases, loads or remaps any name (:data:`_RENAMES_PROGRAMS`), since a
    ``cut() { printf 'PATH=1'; }`` prints what it likes. So is grep once the command names ``GREP_OPTIONS`` (quotes
    and ``$'…'`` taken off), which BSD grep reads its options from: ``--label=…`` and ``-H`` put words before the
    count (round 1 of #1017). The other producers take nothing from the environment that adds words."""
    if _STATE.get("sourced") or any(_once(_renames_programs, text) for text in texts):
        return producers
    named = set(_STATE.get("functions", {})) | set(_STATE.get("aliased", set()))
    if _names_grep_options(texts):
        named.add("grep")
    for text in texts:
        named |= _once(_defined_names, text, producers)
    return frozenset(named & producers)


def _defined_names(text: str, names: frozenset[str]) -> set[str]:
    """Which of ``names`` ``text`` defines as a function."""
    return {
        name
        for name in names
        if re.search(rf"(?:^|[\s;&|(){{}}`])(?:function\s+(?:[\w.-]+\s+)*{name}\b|{name}\s*\(\s*\))", text)
    }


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
            if re.match(r"\$\{(?:!(?!" + _INDEX_LIST + r")|\([^)]*[eP%])", inner):
                out.append(inner)  # `${!x}`, `${(e)x}`, `${(P)x}`, `${(%)x}`: the value is read again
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


# The words that make a command's arguments or assignments arithmetic (:data:`_ARITH_CONTEXT`,
# :data:`_ARITH_ARGUMENT`, :data:`_INTEGER_DECLARED`), and the options among them (`-i`, `-eq`).
_ARITH_WORDS = frozenset(
    ("let", "declare", "typeset", "local", "export", "readonly", "integer", "float", "shift", "return", "exit")
    + ("break", "continue", "repeat", "printf", "print", "test", "[", "ulimit")
)
_OPTION_WORD = re.compile(r"[-+][A-Za-z0-9]+")


def _plain_words(shell: str) -> str:
    """``shell`` with each quoted or escaped word that is one of :data:`_ARITH_WORDS` or an option written plain:
    the shell takes the quotes off before it runs ``'let' y=x``, ``\\let``, ``$'let'`` or ``declare ''-i y``
    (round 1 of #1017), and the patterns that find arithmetic read the word as written."""
    if not re.search(r"[\\'\"]", shell):
        return shell
    out: list[str] = []
    last = 0
    for at, word in _shell_words(shell):
        if not re.search(r"[\\'\"]", word):
            continue
        parts = _value_parts(_ansi_c(word))
        if parts is None or len(parts) != 1:
            continue
        if parts[0] in _ARITH_WORDS or _OPTION_WORD.fullmatch(parts[0]):
            out += [shell[last:at], parts[0]]
            last = at + len(word)
    return "".join(out) + shell[last:]


def _quoted_assignment(word: str) -> tuple[str, str] | None:
    """The name and value, as a shell word, of a quoted assignment a builtin of :data:`_DECLARERS` takes
    (``'a=([x]=1)'``, ``"x=$v"``), or None. bash parses an array's value again, so its quotes are taken off and
    its expansions kept (``"a=([$k]=1)"`` reads k's value as arithmetic); a plain value is the literal it spells,
    or, when it holds an expansion, the word with its quotes taken off."""
    parts = _value_parts(_ansi_c(word))
    bare = parts[0] if parts is not None and len(parts) == 1 else re.sub(r"[\\'\"]", "", _ansi_c(word))
    assign = _ASSIGN_WORD.match(bare)
    if assign is None:
        return None
    name, value = bare[: assign.end()].split("[")[0].rstrip("+="), bare[assign.end() :]
    if value.startswith("(") or parts is None or len(parts) != 1:
        return name, value
    return name, "'" + value.replace("'", "'\\''") + "'"


# An element of an array assignment that sets an index (`a=([x]=1)`): bash reads an indexed array's index as
# arithmetic (round 1 of #1017).
_ELEMENT_INDEX = re.compile(r"\[([^\]]*)\]\+?=")


_Facts = tuple[
    bool, bool, set[str], set[str], dict[str, list[str]], dict[str, set[str]], dict[str, list[str]], bool, set[str]
]


def _live_shell(shell: str) -> str:
    """``shell`` with the quoted text the shell doesn't expand blanked out: single quotes, and double quotes that
    hold no ``$``."""
    live = list(shell)
    for a, b in _quoted_spans(shell):
        if not (shell[a] == '"' and "$" in shell[a:b]):
            live[a:b] = "\0" * (b - a)
    return "".join(live)


def _arith_facts(text: str) -> _Facts:
    """:func:`_read_arith_facts` of ``text``, read once per command (:func:`_once`). What it reads besides the text is
    which producers the command redefines, so that is kept apart."""
    return _once(_read_arith_facts, text, also=_STATE.get("redefined", frozenset()))


def _read_arith_facts(text: str) -> _Facts:
    """What ``text`` tells about setting PATH through a value read as arithmetic (``x=PA''TH=1; (( x ))``,
    round 3 of #879): whether it reads a value as arithmetic; whether a value it gives could spell a PATH
    assignment (:func:`_forms_path`); the variables it sets to a value the gate can't read (``$'…'``, a command's
    output, another variable, ``read``, ``printf -v``); the names arithmetic reads (:func:`_arith_reads`); and the
    literal pieces of each variable's values, since arithmetic reads a name's value as arithmetic in turn. Then,
    for a value set from line numbers (:func:`_line_number_subs`), the variables that must hold a literal word for
    it to be read, and each variable's values as written, to check that; and, last, the variables set from input
    (``read``, ``printf -v``), which :func:`_eval_sink` keeps apart from the values it reads itself.

    Only what the shell reads as shell counts (round 4): not a here-document's body but for the expansions an
    unquoted delimiter runs, not single-quoted text, and double-quoted text only where it expands, so a program
    handed to ``python3 -``, ``-c`` or ``<<<`` is data. Values are read from the shell's words, quotes taken off
    and pieces joined (``x='PA'"TH=1"``), array elements, ``for`` items and ``${x:=…}`` too."""
    shell, bodies = _split_heredocs(text)
    shell = _plain_words(shell)
    masked = _live_shell(shell)
    printf = any(
        _PRINTF_NUMERIC.match(shell, m.start()) for m in re.finditer(r"(?:^|(?<=[\s;&|(){}`]))print(?:f)?\b", masked)
    )
    context = bool(_ARITH_CONTEXT.search(masked) or printf)
    context = context or any(expands and _BODY_ARITH.search(body) for body, expands in bodies)
    risky = False
    unread: set[str] = set()
    assigned: dict[str, list[str]] = {}
    needs: dict[str, set[str]] = {}
    written: dict[str, list[str]] = {}
    from_input: set[str] = set()

    indexes: list[str] = []

    def judge(name: str, raw: str) -> None:
        nonlocal risky
        elements = [w for _at, w in _shell_words(raw[1:-1])] if raw.startswith("(") else [raw]
        for element in elements:
            if raw.startswith("(") and (index := _ELEMENT_INDEX.match(element)):
                indexes.append(index[1])  # `a=([x]=1)`: x is read as arithmetic
                element = element[index.end() :]
            written.setdefault(name, []).append(element)
            parts = _value_parts(element)
            plain, files = _line_number_subs(element)
            if files:
                needs.setdefault(name, set()).update(files)
            if parts is None or re.search(r"\$(?![(\[]|$)", plain.replace("$((", "").replace("$[", "")):
                unread.add(name)  # `$'…'`, a command's output, another variable's value: the gate can't read it
            if parts is not None:
                assigned.setdefault(name, []).extend(parts)
                risky = risky or _forms_path(parts)

    words = _shell_words(shell)
    # The words env takes before the program it runs, its assignments among them, wherever env stands
    # (`env 'PS4=…' bash`, `exec /usr/bin/env -u X 'PS4=…' bash`, `arch -arm64 \env …`; rounds 7 and 8 of #1017).
    env_words = _env_words([w for _at, w in words])
    head = True
    command = ""
    for k, (_at, word) in enumerate(words):
        assign = _ASSIGN_WORD.match(word)
        if head and assign is None:
            command = _plain_words(word)
        env_args = k in env_words
        if assign is not None:
            judge(re.match(r"[A-Za-z_][A-Za-z0-9_]*", word)[0], word[assign.end() :])  # type: ignore[index]
        elif (
            not head
            and re.search(r"[\\'\"]", word)
            and (quoted := _quoted_assignment(word)) is not None
            and (command in _DECLARERS or env_args or _SHELL_READ_NAME.fullmatch(quoted[0]))
        ):
            # `declare -a 'a=([x]=1)'` (bash parses the value again), `export $'PS\x34'"=$x"`, `env 'PS4=…'`; and a
            # name a shell reads at startup, whatever program takes the word (`sudo 'PS4=…' bash`, `arch -e 'PS4=…'`,
            # `$E 'PS4=…'` with E=env): no list of the programs that set a variable is complete (round 9 of #1017)
            judge(*quoted)
        elif head and _unshield(word) in _VALUE_READERS:  # `read x`, `printf -v x …`: a value from input
            args = []
            for _at2, w in words[k + 1 :]:
                if w in _COMMAND_START or w in ("<", ">"):
                    break
                args.append(_unshield(w))
            read_in = {t.split("?")[0] for t in _targets(_unshield(word), args)}
            unread |= read_in
            from_input |= read_in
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
    if indexes:
        context = True
        reads += "".join("\n" + index for index in indexes)
    direct = _arith_unreadable(reads)
    return context, risky, unread, set(_IDENTIFIER.findall(reads)), assigned, needs, written, direct, from_input


def _known_arith_facts(text: str) -> _Facts:
    """:func:`_arith_facts`, read once per command for a text: every segment asks about every text."""
    known: dict[tuple[str, frozenset[str]], tuple[_Facts, bool]] = _STATE["arith_facts"]
    key = (text, _STATE["redefined"])
    unparsed, _STATE["unparsed"] = _STATE["unparsed"], False
    if key not in known:
        facts = _arith_facts(text)
        known[key] = (facts, _STATE["unparsed"])
    _STATE["unparsed"] = unparsed or known[key][1]  # what reading it found unparsed counts each time
    return known[key][0]


def _arith_through_value(texts: list[str]) -> bool:
    """Whether the command may set PATH through a value read as arithmetic (:func:`_arith_facts`): it reads some
    value as arithmetic, and a value could spell a PATH assignment, or one the gate can't read reaches arithmetic,
    by name or through another variable's value. Facts come from every text at once: a nested shell reads the
    values its parent exports."""
    _STATE["redefined"] = _redefined_producers(texts)
    facts = [_known_arith_facts(text) for text in texts]
    if not any(f[0] for f in facts):
        return False
    if any(f[1] or f[7] for f in facts):  # a risky literal, or `(( $(…) ))`, `(( $1 ))`, `(( x$v ))`
        return True
    unread = set().union(*(f[2] for f in facts)) | _INPUT_NAMES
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
    return bool(unread & reached)


# What a value's literal text may run if the shell reads it again: any `$` or backtick (`$(…)` itself, or a piece that
# joins into one with another value's: `p='$'; x="a[${p}(…)]"`), a process substitution (over-read: a subscript may
# not run one, but nothing legitimate writes one there), and a zsh glob qualifier that runs code (`*(e.cmd.)`,
# `*(+fn)`, `(#q…)`), which `${~v}` and GLOB_SUBST read (round 1 of #1017).
_HELD_SUBSTITUTION = re.compile(r"[$`]|[<>=]\(|\((?:#q)?[^()|]*?(?:e[^\w\s()]|\+[A-Za-z_])")
# Where the shell reads a variable's VALUE as a name or as code, beside arithmetic (:func:`_arith_reads`): zsh's
# `${(e)v}` (runs its expansions), `${(%)v}` (prompt expansion runs `$(…)`) and `${(P)v}`, and `${~v}` or `$~v` (the
# value is a glob pattern, whose qualifiers run code); bash's `${v@P}` and `${!v}` (not `${!a[@]}`, a list of
# indices); and a `-v` or `-R` test of an expansion (`[[ -v $x ]]`), which evaluates the name's subscript.
_EVAL_FLAGS = re.compile(r"\$\{\(([^)]*)\)[#^=~+]*([A-Za-z_][A-Za-z0-9_]*)")
_EVAL_PROMPT = re.compile(r"\$\{!?([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?@P\}")
_EVAL_INDIRECT = re.compile(rf"\$\{{!(?!{_INDEX_LIST})([A-Za-z_][A-Za-z0-9_]*)")
_EVAL_GLOB = re.compile(r"\$\{(?:\([^)]*\))?[#^=+]*~[#^=~+]*([A-Za-z_][A-Za-z0-9_]*)|\$~+([A-Za-z_][A-Za-z0-9_]*)")
# `${~${v}}`, `${(e)${v}}`: flags on a nested expansion, whose names are read again.
_EVAL_NESTED = re.compile(r"\$\{(?:\(([^)]*)\))?([#^=~+]*)(?=\$)")
_TEST_WORD = re.compile(r"(?:^|[\s(){}`])(?:\[\[|\[|test)\s")
_NAME_TEST = re.compile(r"\s-[vR]\s+\"?\$\{?([A-Za-z_][A-Za-z0-9_]*)")
# Any expansion of a name: under GLOB_SUBST each one unquoted is a glob pattern.
_EVAL_EXPANSION = re.compile(r"\$\{?(?:\([^)]*\))?[#^=~+]*([A-Za-z_][A-Za-z0-9_]*)")
# zsh's `print -P`: prompt expansion, which runs `$(…)` and backticks under PROMPT_SUBST.
_PROMPT_PRINT = re.compile(r"(?:^|[\s(){}`])print\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*P")
# The commands that turn zsh's options on or off (round 3 of #1017).
_OPTION_SETTERS = frozenset(("setopt", "unsetopt", "set", "emulate", "zsh"))
# zsh's hook arrays: each names functions zsh runs before a prompt, a command, a directory change and the rest.
_HOOK_ARRAYS = frozenset(
    ("precmd_functions", "preexec_functions", "chpwd_functions", "periodic_functions", "zshexit_functions")
    + ("zshaddhistory_functions",)
)
# The variables a shell expands as a prompt: bash's `set -x` expands PS4, zsh's `print -P` and PROMPT_SUBST the rest.
_PROMPTS = frozenset(
    ("PS0", "PS1", "PS2", "PS3", "PS4", "PROMPT", "PROMPT2", "PROMPT3", "PROMPT4", "RPROMPT", "RPROMPT2", "RPS1")
    + ("RPS2", "SPROMPT")
)


def _bare_word(word: str) -> str | None:
    """The shell word ``word`` with its quotes taken off, or None when it holds an expansion."""
    parts = _value_parts(_ansi_c(word))
    return parts[0] if parts is not None and len(parts) == 1 else None


def _shell_modes(texts: list[str]) -> tuple[bool, bool]:
    """Whether the command may turn on zsh's GLOB_SUBST and PROMPT_SUBST, read from the arguments of ``setopt``,
    ``unsetopt``, ``set -o``/``+o``, ``emulate`` (and its ``-o``), ``zsh -o``/``--name`` and ``options[…]`` only,
    so a grep pattern or a message that names the option is none; an assignment to the whole ``options`` array
    (``options+=(globsubst on)``, ``set -A options``, ``${(AA)options::=…}``) may turn on either. ``no`` before a
    name turns it the other way (``setopt noglobsubst`` is off, ``unsetopt noglobsubst`` on), ``emulate sh`` and
    ``ksh`` turn both on, and an argument built as the command runs (``setopt ${o}t``, ``options[$o]``) or a pattern
    (``setopt -m``) may turn on either."""
    modes = {"globsubst": False, "promptsubst": False}

    def turn(word: str | None, on: bool) -> None:
        if word is None or re.search(r"[*?\[]", word):
            modes.update(globsubst=True, promptsubst=True)
            return
        name = re.sub(r"[-_]", "", word).lower()
        if name.startswith("no") and name[2:] in modes:
            name, on = name[2:], not on
        if name in modes and on:
            modes[name] = True

    for text in texts:
        shell = _split_heredocs(text)[0]
        live = _live_shell(shell)
        for m in re.finditer(r"(?<![\w$])options\[", live):  # `options[globsubst]=on`
            turn(_bare_word(shell[m.end() : _closing(shell, m.end() - 1) - 1]), True)
        if re.search(r"\$\{(?:\([^)]*\))?options:{1,2}=", live):  # `: ${(AA)options::=…}`
            turn(None, True)
        words = _shell_words(shell)
        head, command, previous = True, "", ""
        for _at, word in words:
            assign = _ASSIGN_WORD.match(word)
            if assign is not None and re.match(r"options\+?=", word):  # `options+=(globsubst on)`
                turn(None, True)
            if head and assign is None:
                command = _bare_word(word) or ""
            elif not head and command in _OPTION_SETTERS and word not in _COMMAND_START:
                bare = _bare_word(word)
                if command in ("set", "zsh", "emulate") and previous in ("-o", "+o"):
                    turn(bare, previous == "-o")  # `emulate zsh -o globsubst` (round 4 of #1017)
                elif command == "set" and previous in ("-A", "+A") and bare in (None, "options"):
                    turn(None, True)  # `set -A options …`
                elif command == "setopt" and bare != "-m":
                    turn(bare, True)
                elif command == "unsetopt":
                    turn(bare, False)
                elif command == "emulate" and (bare is None or bare in ("sh", "ksh")):
                    modes.update(globsubst=True, promptsubst=True)
                elif command == "zsh" and bare is not None and bare.startswith("--"):
                    turn(bare[2:], True)
                elif command in ("set", "zsh") and bare is None:
                    modes.update(globsubst=True, promptsubst=True)  # `set -o $o`, `set -$flags`
                previous = bare or ""
            head = word in _COMMAND_START_WORDS or (head and assign is not None)
            if head:
                command, previous = "", ""
    return modes["globsubst"], modes["promptsubst"]


def _prompt_code(value: str) -> tuple[bool, set[str]]:
    """Whether a prompt variable's value (:data:`_PROMPTS`), as written, holds what prompt expansion runs (a
    substitution or a backtick, or text the gate can't read), and the variables expanded as it is assigned, whose
    text the prompt stores and runs in turn: ``PS4=$x`` and ``PS4="$x"`` keep what x holds (round 4 of #1017). A
    plain ``${LINENO}`` or ``$x`` the value keeps literal (``PS4='+ ${LINENO}: '``) is expanded once and passes."""
    parts = _value_parts(_ansi_c(value))
    if parts is None:
        return True, set()
    held = bool(re.search(r"[$`]|[<>=]\(", _NUMBER_REF.sub("", _PLAIN_REF.sub("", "".join(parts)))))
    live = _live_shell(value)
    # `PS4=$1`, `"$*"`, `${!n}`: a positional or special parameter, or a name's name, holds what the gate can't read
    # (`$?`, `$#`, `$$` and `$!` are numbers).
    held = held or bool(re.search(r"\$(?:[0-9*@_-]|\{[#]?[0-9*@_-]|\{!)", live))
    return held, set(_EVAL_EXPANSION.findall(live))


# Each program's options that take a value, short letters and long names (`env -u X`, `env -S '…'`): the value is
# the option's word, not the program's (round 6 of #1017).
_PREFIX_VALUES = {
    "env": ("uPCS", ("--unset", "--chdir", "--split-string", "--default-signal", "--ignore-signal", "--block-signal")),
}
# A shell's name: bash, zsh and their versioned names (`bash5`, `zsh-5.9`), and sh, dash and ksh (round 6).
_SHELL_NAME = re.compile(r"(?:bash|zsh)[\w.+-]*|(?:da|k)?sh(?:[\d.-][\w.-]*)?")
# Programs that never run their words as a command, so a shell's name among them is text (`grep bash -i`).
_TEXT_PROGRAMS = frozenset(
    (
        *("grep", "egrep", "fgrep", "ggrep", "ugrep", "ug", "zgrep", "zegrep", "zfgrep", "bzgrep", "xzgrep"),
        *("pcregrep", "pcre2grep", "rg", "ag", "ack", "git", "lsof", "pgrep", "pkill", "ps", "killall"),
        *("echo", "printf", "print", "man", "which", "whereis", "type"),
    )
)


def _env_end(words: list[str], j: int) -> int:
    """The index just past the arguments of an env at ``words[j]``: its options with their values (``-u X``,
    ``-S '…'``) and its assignments, quoted too (``'PS4=…'``), up to the program it runs or a word built as the
    command runs. Any word that names env starts them, wherever it stands (``arch -arm64 env …``,
    ``find . -exec env …``): no list of the programs that run their words as a command is complete (round 8)."""
    value = False
    i = j + 1
    while i < len(words):
        word = words[i]
        if word in _COMMAND_START or word in ("<", ">"):
            break
        bare = _bare_word(word)
        if value:
            value = False
        elif _ASSIGN_WORD.match(word) or _quoted_assignment(word) is not None:
            pass
        elif bare is None or not bare.startswith("-"):
            break
        else:
            value = _takes_value(bare, "env") or _split_held(bare) == ""
        i += 1
    return i


def _env_words(words: list[str]) -> set[int]:
    """The indexes of the words every env in ``words`` takes before the program it runs (:func:`_env_end`)."""
    found: set[int] = set()
    for j, word in enumerate(words):
        if _runner_name(word) == "env":
            found.update(range(j + 1, _env_end(words, j)))
    return found


def _takes_value(bare: str, prefix: str) -> bool:
    """Whether ``bare``, an option of ``prefix`` (:data:`_PREFIX_VALUES`), takes the next word as its value:
    ``-u``, a cluster ending in one (``-iu``), or a long name without ``=``; ``-uX`` and ``--unset=X`` hold it."""
    letters, names = _PREFIX_VALUES.get(prefix, ("", ()))
    if bare in names:
        return True
    if re.fullmatch(r"-[A-Za-z]+", bare):
        first = next((i for i, c in enumerate(bare[1:], 1) if c in letters), None)
        return first == len(bare) - 1
    return False


# A name a shell reads as it starts or prompts: set in an `env -S` value, the gate can't follow it.
_SHELL_READ_NAME = re.compile(r"R?PS\d|R?PROMPT\w*|ENV|BASH_ENV|ZDOTDIR|SHELLOPTS|BASHOPTS|BASH_FUNC_\S*|IFS")


def _split_held(bare: str) -> str | None:
    """The ``-S``/``--split-string`` value an ``env`` option word ``bare`` holds: the rest of the word
    (``-S'…'``, ``-iS'…'``, ``--split-string=…``), ``""`` when it is the next word, or None for another option
    (``-uS`` is ``-u`` with the value ``S``)."""
    if bare.startswith("--split-string"):
        return bare.partition("=")[2]
    if not re.match(r"-[A-Za-z]", bare):
        return None
    letters = _PREFIX_VALUES["env"][0]
    for i, c in enumerate(bare[1:], 1):
        if not c.isalpha():
            return None
        if c in letters:
            return bare[i + 1 :] if c == "S" else None
    return None


def _split_unplaced(value: str) -> bool:
    """Whether an ``env -S`` ``value`` may hide what the gate must see: an expansion, escape or quote env acts on
    (``$``, a backquote, a backslash, a quote), a shell it starts, or a name such a shell reads (``PS4=…``,
    ``PROMPT_COMMAND=…``). A plain value (``env -S 'FOO=1 ls'``) is placed."""
    if re.search(r"[$`\\\"']", value):
        return True
    for word in value.split():
        if _SHELL_NAME.fullmatch(word.rsplit("/", 1)[-1]):
            return True
        name = re.match(r"([A-Za-z_]\w*)=", word)
        if name and _SHELL_READ_NAME.fullmatch(name.group(1)):
            return True
    return False


def _replaced(word: str, before: list[str]) -> bool:
    """Whether ``word`` holds the string a program before it (``before``) replaces with its input:
    ``{}``, or the value of ``-I``/``-J``/``--replace`` (``xargs -I % env %``; round 9 of #1017)."""
    bare = _bare_word(word)
    if bare is None:
        return False
    marks = {"{}"}
    for i, w in enumerate(before):
        b = _bare_word(w) or ""
        if attached := re.fullmatch(r"-[IJ](.+)|--replace=(.+)", b):
            marks.add(attached[1] or attached[2])
        elif b in ("-I", "-J") and i + 1 < len(before):
            marks.add(_bare_word(before[i + 1]) or "{}")
    return any(mark in bare for mark in marks)


# A bash function exported as a variable (`BASH_FUNC_name%%=() { …; }`): bash defines it as it starts.
_BASH_FUNC = re.compile(r"BASH_FUNC_[^=\s]*=")


def _pipes(words: list[str]) -> list[int]:
    """Where ``words`` pipe output into a command: each ``|`` and ``|&`` (``|`` then ``&``), never ``||``."""
    return [
        i for i, word in enumerate(words) if word == "|" and words[i - 1 : i] != ["|"] and words[i + 1 : i + 2] != ["|"]
    ]


def _feeds_anywhere(words: list[str]) -> bool:
    """Whether ``words`` feed some command's input from anywhere but a pipe: a redirect from a file, a here-string, a
    here-document or a process substitution (``<``, ``<<<``, ``<<``, ``<(``, ``<&``), an output process substitution
    (``>(…)``), whose commands read what is written, or a coprocess, which reads what the shell writes."""
    return (
        "<" in words
        or "coproc" in words
        or any(word == ">" and words[i + 1 : i + 2] == ["("] for i, word in enumerate(words))
    )


def _defers(words: list[str]) -> bool:
    """Whether ``words`` define code that runs later, wherever it is called from: a function (``f() {…}``,
    ``function f``) or a trap. A pipe anywhere may then feed a command written before it (``f() { xargs env; }; … |
    f``)."""
    return (
        "function" in words
        or "trap" in words
        or any(word == "(" and words[i + 1 : i + 2] == [")"] for i, word in enumerate(words))
    )


def _reads_input(texts: list[list[str]], at: int, k: int) -> bool:
    """Whether the command at ``texts[at][k]`` may read input (round 11 of #1017: the whole command, as #1018 found).
    Its own text feeds input anywhere but through a pipe (:func:`_feeds_anywhere`: ``{ xargs env; } < f``, ``… >
    >(xargs env)``), or pipes before it (``… |& xargs env``, ``… | { xargs env; }``), or pipes anywhere and defines code
    that runs later (:func:`_defers`); or another text the walk read (a ``bash -c`` program, a substitution) feeds input
    at all. A pipe after the command feeds only what follows it: ``sudo env | grep X``, ``ls env | head``."""
    words = texts[at]
    if _feeds_anywhere(words) or any(i < k for i in _pipes(words)) or (_pipes(words) and _defers(words)):
        return True
    return any(_feeds_anywhere(other) or _pipes(other) for n, other in enumerate(texts) if n != at)


def _arch_unplaced(words: list[str], k: int) -> bool:
    """Whether the ``arch`` at ``words[k]`` may set a variable from a value built as the command runs (``arch -e "$x"
    bash``: rounds 10 and 11), wherever arch stands (``command arch``, ``exec arch``, ``timeout 5 arch``). A word
    built as the command runs among its options may be ``-e`` and its value, so it counts too (``arch $o -e "$x"``,
    round 12)."""
    i = k + 1
    while i < len(words) and not _ends_command(words, i):
        bare = _bare_word(words[i])
        if bare is None:
            return True
        if not re.match(r"-[A-Za-z0-9-]", bare):
            return False
        if bare in ("-e", "-d", "-arch"):
            if bare == "-e" and i + 1 < len(words) and _bare_word(words[i + 1]) is None:
                return True
            i += 1
        i += 1
    return False


# The most `env -S` values one command's walk splits into command lines of their own (round 12 of #1017).
_MAX_SPLIT_TEXTS = 64

# A word that is one variable's value and nothing else: `$a`, `${a}`, `"$a"`, `"${a}"`.
_WHOLE_VARIABLE = re.compile(r'"?\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})"?')


def _literal_values(all_words: list[list[str]]) -> tuple[dict[str, set[str]], set[str], set[str]]:
    """Every literal value each name is given in an assignment word anywhere in the command's texts (``a=arch``,
    ``export a=arch``), and the names set any other way too: by a value built as the command runs, ``+=``, an array
    or an element, or a word that names them (``for a in …``, ``read a``, ``printf -v a``, ``declare a``). The
    values only ever add runners (:func:`_runner_names`), so one set in a subshell or replaced later can only add a
    check; a name set any other way is never settled by them (round 13 of #1017). The third set: names set from a
    positional parameter only (``cmd=$1; shift; $cmd "$@"``), a wrapper the walk follows through its calls."""
    values: dict[str, set[str]] = {}
    unsettled: set[str] = set()
    positional: set[str] = set()
    for words in all_words:
        for i, word in enumerate(words):
            if words[i - 1 : i] == ["for"] and re.fullmatch(r"[A-Za-z_]\w*", word):
                # `for a in arch ls; do $a …`: a loop over literal words gives the name those values, as `a=arch` does
                end = next((j for j in range(i + 1, len(words)) if words[j] in _COMMAND_START), len(words))
                items = [_bare_word(w) for w in words[i + 2 : end]] if words[i + 1 : i + 2] == ["in"] else [None]
                if all(item and not re.search(r"[*?\[]", item) for item in items):
                    values.setdefault(word, set()).update(item for item in items if item)
                    continue
            match = re.match(r"([A-Za-z_]\w*)(\[[^\]]*\])?(\+?)=", word)
            rest = word[match.end() :] if match else word
            if match:
                bare = _bare_word(rest)
                if not match.group(2) and not match.group(3) and _PARAMETER.fullmatch(rest):
                    positional.add(match.group(1))
                elif match.group(2) or match.group(3) or bare is None or bare.startswith("("):
                    unsettled.add(match.group(1))
                if bare is not None:  # `cmd=''` too: the empty value a call with no argument gives
                    values.setdefault(match.group(1), set()).add(bare)
            unsettled.update(re.findall(r"(?<![\w$])(?<!\$\{)(?<!\$\{#)([A-Za-z_]\w*)(?!\w)", rest))
    return values, unsettled, positional


# A program word that is a positional parameter (`"$@"`, `$1`, `"$@[1]"`): a wrapper the walk follows through its
# calls, where the words it runs are written out.
_POSITIONAL = re.compile(r'"?\$\{?[@*0-9]')
# An assigned value that is one positional parameter: `$1`, `"${2}"`.
_PARAMETER = re.compile(r'"?\$(?:[0-9]|\{[0-9]+\})"?')


def _runner_names(word: str, values: tuple[dict[str, set[str]], set[str], set[str]], program: bool) -> set[str]:
    """The programs ``word`` may run: its own name, and when it is one variable's value, the name of each literal
    value that variable is given (``a=arch; $a -e "$x"``: round 12 of #1017). A command's own program built as the
    command runs from variables any other way (``$a$b``, ``"${a[@]}"``, ``read a``, ``a=arch$b``) may be arch or env,
    so both checks judge it (round 13); those checks hold only on what may set a variable unseen, so ``$cmd "$f"``
    passes. One built by a command substitution (``$(…)``, a backquote) is the built-command-word rule's."""
    literal, unsettled, positional = values
    match = _WHOLE_VARIABLE.fullmatch(word)
    name = (match.group(1) or match.group(2)) if match else None
    names = {_runner_name(word)} | {_runner_name(value) for value in literal.get(name or "", set())}
    settled = name is not None and name in literal and name not in unsettled
    wrapper = name is not None and name in positional and name not in unsettled and name not in literal
    # A path whose last part is written out names its program (`"$PWD/run.sh"`; `"$d/arch"` is arch by its name).
    tail = word.rsplit("/", 1)[1] if "/" in word else word
    built = re.search(r"[$`]", tail) is not None and not _POSITIONAL.match(word) and "$(" not in word
    if program and built and not settled and not wrapper:
        names |= {"arch", "env"}
    return names


def _ends_command(words: list[str], i: int) -> bool:
    """Whether ``words[i]`` is past the end of its command's words: the end, a command separator or a redirect
    (``2>/dev/null`` too)."""
    if i >= len(words) or words[i] in _COMMAND_START or words[i] in ("<", ">"):
        return True
    return words[i].isdigit() and words[i + 1 : i + 2] in (["<"], [">"])


def _env_unplaced(texts: list[str]) -> bool:
    """Whether some ``env`` has a word before its program the gate can't place (round 6 of #1017): one built as the
    command runs (``env $o 'PS4=…' bash``), or a ``-S``/``--split-string`` value env splits into assignments and a
    program that may expand, start a shell or set a name it reads (:func:`_split_unplaced`:
    ``env -S 'PS4=… bash -xc :'``). Either may set a prompt or PROMPT_COMMAND unseen. Any word that names env counts,
    wherever it stands (:func:`_env_end`), and an env that sets something is held too when a word before it in its
    command is built as the command runs (``timeout $t env 'PS4=…' bash``: rounds 7 and 8). An env that isn't its
    command's own program and has no program of its own, or one another program fills in (:func:`_replaced`), takes
    its words from input: ``… | xargs env`` (round 9), when its command reads input (:func:`_reads_input`) or another
    program fills in its program word (:func:`_replaced`); ``env | grep X``, ``ls env`` and ``python3 -m venv env``
    run no program from input (round 10). A word in a command whose program never runs its words
    (:data:`_TEXT_PROGRAMS`) is text. Two more setters are held: an exported bash function (:data:`_BASH_FUNC`, any
    program: ``arch -e 'BASH_FUNC_x%%=…'``) and an ``arch -e`` value built as the command runs (round 10), wherever
    arch stands (:func:`_arch_unplaced`, round 11). Input is judged on the whole command (round 11): ``… |& xargs env``,
    ``… | { xargs env; }``. Round 12: an ``env -S`` value is walked as a command line of its own (``… | env -S 'nice
    xargs env'``), a word a variable names counts as each literal value it is given (:func:`_runner_names`: ``a=arch;
    $a -e "$x"``; a program word built any other way is the built-command-word rule's)."""
    all_words = [[w for _at, w in _shell_words(_split_heredocs(text)[0])] for text in texts]
    values = _literal_values(all_words)

    def walk_split(value: str) -> None:
        # An `env -S` value is a command line of its own (`… | env -S 'nice xargs env'`, round 12): walk it like one.
        all_words.append([w for _at, w in _shell_words(value)])

    for at, words in enumerate(all_words):  # grows as split values are found
        if at >= len(texts) + _MAX_SPLIT_TEXTS:
            return True  # more `env -S` values than the walk follows: held, never skipped (round 13)
        start, program, head = 0, "", True
        for k, word in enumerate(words):
            if word in _COMMAND_START:
                start, program, head = k + 1, "", True
                continue
            is_program = head and not _ASSIGN_WORD.match(word) and word not in _COMMAND_START_WORDS and word != "exec"
            head = head and not is_program
            if not program and not _ASSIGN_WORD.match(word):
                program = _runner_name(word)
            if program in _TEXT_PROGRAMS:
                continue  # `echo env 'PS4=hi'`, `git log --grep env`: text, not a program run
            if _BASH_FUNC.match(re.sub(r"[\\'\"]", "", _ansi_c(word))):
                return True  # `arch -e 'BASH_FUNC_x%%=() { …; }' bash -c x`: bash imports the function (round 10)
            names = _runner_names(word, values, is_program)
            if "arch" in names and _arch_unplaced(words, k):
                return True  # `command arch -e "$x" bash`: a variable set from a value built as the command runs
            if "env" not in names:
                continue
            end, before = _env_end(words, k), words[start:k]
            if not all(_ASSIGN_WORD.match(w) or w in _COMMAND_START_WORDS or w == "exec" for w in before) and (
                (end < len(words) and _replaced(words[end], before))
                or (_ends_command(words, end) and _reads_input(all_words, at, k))
            ):
                return True  # `… | xargs env`, `xargs -I{} env {} bash`: env's words come from input (round 9)
            if end == k + 1:
                continue  # an env with no option or assignment sets nothing
            if any(
                _bare_word(w) is None and not _ASSIGN_WORD.match(w) and before[i - 1 : i] not in (["<"], [">"])
                for i, w in enumerate(before)
            ):
                return True
            value = split = False
            for w in words[k + 1 :]:
                if w in _COMMAND_START or w in ("<", ">"):
                    break
                bare = _bare_word(w)
                if value:
                    value = False
                    if split and (bare is None or _split_unplaced(bare)):
                        return True
                    if split and bare:
                        walk_split(bare)
                    continue
                if bare is None:
                    return True
                if _ASSIGN_WORD.match(bare) or _quoted_assignment(w) is not None:
                    continue
                if not bare.startswith("-") or bare == "--":
                    break
                held = _split_held(bare)
                if held:
                    if _split_unplaced(held):
                        return True
                    walk_split(held)
                    continue
                split = held is not None
                value = split or _takes_value(bare, "env")
    return False


# A shell's long options that take the next word as their value.
_SHELL_VALUE_OPTIONS = frozenset(("--rcfile", "--init-file"))


def _interactive_args(args: list[str], script: Callable[[str], bool] = lambda _w: False) -> tuple[bool, bool]:
    """Whether a shell's arguments ``args`` make it interactive: ``-i``, alone or in a cluster (``-xi``),
    ``--interactive`` or zsh's ``-o interactive``; or an option built as the command runs (``bash $o``). And whether
    they give it ``-c`` (alone or in a cluster: ``-ic``), so it runs that string, with no prompt shown, and no
    startup file of their own: ``bash --rcfile /dev/stdin -i -c ':' <<< '…'`` runs its input first (round 7). A
    built word ``script`` says can only be a script's path (``f=docs/x.sh; bash "$f"``: :func:`_script_value`) is
    the script, which ends the options, like any other operand."""
    previous = ""
    interactive = string = rcfile = False
    for word in args:
        if word in _COMMAND_START or word in ("<", ">"):
            break
        bare = _bare_word(word)
        if bare is None and previous not in ("-o", "+o", *_SHELL_VALUE_OPTIONS) and script(word):
            break
        if bare is None:
            return True, False
        if previous in ("-o", "+o"):
            if previous == "-o" and re.sub(r"[-_]", "", bare).lower() == "interactive":
                interactive = True
        elif previous in _SHELL_VALUE_OPTIONS or bare in ("-o", "+o"):
            pass
        elif bare == "--" or not bare.startswith(("-", "+")):
            break
        elif bare == "--interactive":
            interactive = True
        elif bare.startswith(tuple(_SHELL_VALUE_OPTIONS)):
            rcfile = True
        elif re.fullmatch(r"-[A-Za-z]+", bare):
            interactive = interactive or "i" in bare[1:]
            string = string or "c" in bare[1:]
        previous = bare
    return interactive, string and not rcfile


# Programs that run nothing and read only what they are given: a `$(…)` of only these feeds no shell outside it.
_LOCAL_FEEDERS = frozenset(
    ("ls", "head", "tail", "sort", "uniq", "cut", "wc", "tr", "cat", "grep", "egrep", "fgrep", "basename", "dirname")
)


def _local_feed(text: str, texts: list[str], words: list[str], sourced: bool) -> bool:
    """Whether ``text`` is a ``$(…)`` body whose feeds (``ls docs/*.md | head -1``) reach only its own commands, so
    no interactive shell outside it is fed (:func:`_interactive_fed`): it names no shell, and every command in it is
    a written-out :data:`_LOCAL_FEEDERS` program that is no function or alias, with nothing sourced. Anything else
    may hand its input on (`$(echo x | g)` with `g` a function that starts a shell), so its feeds count."""
    if sourced or not any(f"$({text})" in other for other in texts if other is not text):
        return False
    if any(_SHELL_NAME.fullmatch(_runner_name(w)) for w in words) or re.search(r"\b(?:ba|z|da|k)?sh\b", text):
        return False
    defined = set(_STATE.get("functions", {})) | set(_STATE.get("aliased", set()))
    head = True
    for word in words:
        if word in _COMMAND_START or word in ("|", "<", ">"):
            head = word != "<" and word != ">"
            continue
        if head and not _ASSIGN_WORD.match(word):
            bare = _bare_word(word)
            if bare is None or bare not in _LOCAL_FEEDERS or bare in defined:
                return False
            head = False
    return True


def _interactive_fed(texts: list[str]) -> bool:
    """Whether the command starts an interactive bash or zsh (:func:`_interactive_args`) while it feeds some
    command's input: a here-string, a here-document, a redirect from a file or a pipe (round 5 of #1017). Such a
    shell runs PROMPT_COMMAND, its prompts and zsh's precmd and preexec hooks around each command it reads, which
    the gate never sees; nothing in a run needs one. Over every text the walk read: ``bash -c 'bash -i' <<< …``
    feeds the inner shell. A shell given ``-c`` runs that string with no prompt, so it is not one (round 6), unless
    it is given a startup file it reads first: ``--rcfile``/``--init-file`` (:func:`_interactive_args`), or a value
    of ``ENV`` (sh, dash, ksh), ``ZDOTDIR`` (zsh) or ``HOME`` (bash, zsh) the command names as a word anywhere
    (``${ENV:=…}``, ``printf -v ENV``, ``read ENV``; ``$HOME`` only reads it: rounds 7 and 8). A shell counts wherever
    its name stands (``timeout $t bash -i``, ``arch -arm64 bash -i``), but not in a command whose program never runs
    its words (:data:`_TEXT_PROGRAMS`: ``grep bash -i``)."""
    interactive = fed = False
    startup = any(
        re.search(r"(?<![\w$])(?:ENV|ZDOTDIR|HOME)\b", re.sub(r"[\\'\"]", "", _ansi_c(text))) for text in texts
    )
    # `bash "$f"` with `f` only ever a script's path runs that script, as #1020's eval-text check reads it.
    sourced = bool(_STATE.get("sourced")) or any(_RENAMES_PROGRAMS.search(text) for text in texts)
    written, unknown = _value_facts(texts)

    def script(word: str) -> bool:
        m = _ONE_EXPANSION.fullmatch(word)
        return m is not None and not sourced and _script_value(m[1] or m[2] or m[3], written, unknown)

    for text in texts:
        words = [w for _at, w in _shell_words(_split_heredocs(text)[0])]
        if _local_feed(text, texts, words, sourced):
            continue
        for k, word in enumerate(words):
            if word == "<" or (word == "|" and "|" not in (words[k - 1 : k] + words[k + 1 : k + 2])):
                fed = True
        program = ""
        for k, word in enumerate(words):
            if word in _COMMAND_START:
                program = ""
                continue
            if not program and not _ASSIGN_WORD.match(word):
                program = _runner_name(word)
            if program in _TEXT_PROGRAMS or not _SHELL_NAME.fullmatch(_runner_name(word)):
                continue
            is_interactive, string = _interactive_args(words[k + 1 :], script)
            if is_interactive and (not string or startup):
                interactive = True
    return interactive and fed


def _prompt_commands(texts: list[str]) -> list[str | None]:
    """Each value the command gives ``PROMPT_COMMAND``, which an interactive bash runs before each prompt, like a
    trap's command (round 4 of #1017): its text with the quotes taken off, or None when it holds an expansion or
    comes from input, so the gate can't read it. An empty one runs nothing."""
    codes: list[str | None] = []
    for text in texts:
        if "PROMPT_COMMAND" not in re.sub(r"[\\'\"]", "", _ansi_c(text)):  # `export $'PROMPT\x5fCOMMAND=…'`
            continue
        facts = _arith_facts(text)
        if "PROMPT_COMMAND" in facts[8]:
            codes.append(None)
        for value in facts[6].get("PROMPT_COMMAND", []):
            code = _bare_word(value)
            if code is None or code.strip():
                codes.append(code)
    return codes


def _eval_reads(shell: str) -> set[str]:
    """The variables whose value the live shell text ``shell`` (:func:`_live_shell`) reads again as a name or as
    code outside arithmetic (:data:`_EVAL_FLAGS` and the rest). A test is read segment by segment, so a long
    command takes linear time."""
    names = {m[2] for m in _EVAL_FLAGS.finditer(shell) if re.search(r"[eP%]", m[1])}
    names |= {m[1] for m in _EVAL_PROMPT.finditer(shell)}
    names |= {m[1] for m in _EVAL_INDIRECT.finditer(shell)}
    names |= {a or b for a, b in _EVAL_GLOB.findall(shell)}
    for m in _EVAL_NESTED.finditer(shell):
        if "~" in m[2] or re.search(r"[eP%]", m[1] or ""):
            names |= set(_EVAL_EXPANSION.findall(shell[m.end() : _closing(shell, m.start() + 1)]))
    for segment in re.split(r"[;&|\n]", shell):
        test = _TEST_WORD.search(segment)
        if test is not None:
            names |= set(_NAME_TEST.findall(segment, test.end() - 1))
    return names


def _held_literal(shell: str, live: str, prompt_subst: bool) -> bool:
    """Whether the shell text ``shell`` (``live`` is :func:`_live_shell`'s) hands a substitution, as written, to a
    spot that evaluates it again: zsh's ``${(e):-'$(…)'}`` or ``${(%):-…}``, and, under PROMPT_SUBST, an argument of
    ``print -P``, quoted or not."""
    for m in re.finditer(r"\$\{\(([^)]*)\)", live):
        if re.search(r"[e%]", m[1]) and re.search(r"\$\(|`", shell[m.end() : _closing(shell, m.start() + 1)]):
            return True
    return prompt_subst and any(re.search(r"\$\(|`", segment) for segment in _prompt_args(shell, live))


def _prompt_args(shell: str, live: str) -> list[str]:
    """The arguments of each ``print -P`` in the shell text ``shell`` (``live`` is :func:`_live_shell`'s), as
    written: up to the end of its command."""
    args = []
    for m in _PROMPT_PRINT.finditer(live):
        end = re.compile(r"[;&|\n]").search(live, m.end())
        args.append(shell[m.end() : end.start() if end else len(shell)])
    return args


def _eval_sink(texts: list[str]) -> str | None:
    """Whether the command may run a command substitution the gate never saw, by having the shell evaluate a value
    again (:data:`EVAL_SINK_FORM`): ``"held"`` when a value as written holds one, a value the gate can't read is
    read again outside arithmetic, a prompt variable holds one (``PS4='$(…)'; set -x``: :func:`_prompt_code`), or
    the command names ``GREP_OPTIONS``, whose words a count then carries; ``"unread"`` when arithmetic reads a value
    the gate can't read, which :data:`PATH_FORM` may name as well; else None.

    Arithmetic reads a variable's value as an expression, by name and through each name in that value in turn, and
    bash expands an array subscript there: ``x='a[$(cat …)]'; echo $((x))`` runs the ``cat`` (so do ``(( x ))``,
    ``let``, an integer variable, ``[[ $x -eq 0 ]]``, ``${b[x]}``, ``${s:x}``, ``a=([x]=1)``, with the builtin's name
    or option quoted too: :func:`_plain_words`); zsh evaluates ``x='$(cat …)'`` there itself, and ``${(e)v}``,
    ``${(%)v}``, ``${~v}``, ``${~${v}}``, ``${!x}``, ``${v@P}``, ``[[ -v $x ]]``, any expansion under GLOB_SUBST and
    ``print -P`` under PROMPT_SUBST (:func:`_shell_modes`) read a value again outside arithmetic; and bash parses a
    quoted array assignment to ``declare`` again (``declare -a 'a=([x]=1)'``: :func:`_quoted_assignment`). So it does
    when one of those reads (:func:`_arith_reads`, :func:`_eval_reads`) reaches a variable whose value, as written,
    holds a substitution or a glob qualifier that runs code (:data:`_HELD_SUBSTITUTION`, quoted or escaped), or one
    the gate can't read at all (a command's output but for a number, ``read``, another variable's value:
    :func:`_arith_facts`); when such a spot holds a substitution as written (:func:`_held_literal`); or when
    arithmetic reads a command's output or a positional parameter itself (``(( $(cat f) ))``, ``(( $1 ))``). Facts
    come from every text the walk read at once, as in :func:`_arith_through_value`: a nested shell reads what its
    parent set. Each Bash call is a shell of its own, so a variable set in one is gone in the next; a value carried
    over in a file comes back through ``read``, ``$(<f)`` or ``$(cat f)``, which count as values the gate can't read.

    A value with a substitution that nothing reads again (``msg='fix `x`'; git commit -m "$msg"``) passes, and so
    does arithmetic on literals, counters, array indices and numbers from ``wc -l``, ``date +%s`` or ``grep -c``. A
    name built from such a value (``printf -v "$x"``, ``read "$x"``, ``declare "$x=1"``) is a target the gate can't
    read, denied as such already (:func:`_target_form`)."""
    _STATE["redefined"] = _redefined_producers(texts)
    if _env_unplaced(texts):  # `env $o 'PS4=…' bash`, `env -S '…'`: an assignment the gate can't place
        return "held"
    facts = [_arith_facts(text) for text in texts]
    # What arithmetic reads counts only in a text that has arithmetic (f[0]): its reads take quoted text too, so a
    # printf's format in a quoted message alone is none.
    direct = any(f[0] and f[7] for f in facts)  # `(( $(cat f) ))`, `(( $1 ))`, `(( x$v ))`
    arith = set().union(*(f[3] for f in facts if f[0]))
    prompt_refs: set[str] = set()  # `PS4=$x`: the prompt stores x's text, and runs it
    for f in facts:
        # zsh's `functions[precmd]=$v` defines a function from a value, and a hook array built from values names
        # functions the gate never sees (round 5 of #1017).
        if "functions" in f[6] or "functions" in f[8] or _HOOK_ARRAYS & f[8]:
            return "held"
        if any(
            _value_parts(_ansi_c(v)) is None or re.search(r"[$`]", v) for n in _HOOK_ARRAYS for v in f[6].get(n, [])
        ):
            return "held"
    for f in facts:  # `PS4='$(cat …)'; set -x`: a prompt runs what its value spells
        for name in _PROMPTS:
            if name in f[8]:
                return "held"
            for value in f[6].get(name, []):
                held_here, refs_here = _prompt_code(value)
                if held_here:
                    return "held"
                prompt_refs |= refs_here
    glob_subst, prompt_subst = _shell_modes(texts)
    again: set[str] = set()  # the names read again outside arithmetic
    for text in texts:
        shell, bodies = _split_heredocs(text)
        live = _live_shell(shell)
        if _held_literal(shell, live, prompt_subst):
            return "held"
        if re.search(r"\$\{(?:\([^)]*\))?functions(?:\[[^\]]*\])?:{1,2}=", live):  # `${functions[f]::=…}`
            return "held"
        again |= _eval_reads(live)
        again |= set().union(*(_eval_reads(body) for body, expands in bodies if expands))
        if glob_subst:
            again |= set(_EVAL_EXPANSION.findall(live))
        if prompt_subst:
            again |= {n for args in _prompt_args(shell, live) for n in _EVAL_EXPANSION.findall(args)}
    again |= prompt_refs
    if not arith and not again:
        return "unread" if direct else None
    hidden = set().union(*(f[8] for f in facts)) | _INPUT_NAMES  # `read x`, `printf -v x`, `$_`, `$REPLY`
    held: set[str] = set()
    refs: dict[str, set[str]] = {}  # a value's plain `$name`: its own value is judged in turn
    written: dict[str, list[str]] = {}
    # `${!m[@]}` lists an associative array's keys, which are words, not numbers.
    indexes = not any(re.search(r"(?:typeset|declare|local)\s+(?:[-+]\w*\s+)*-\w*A", _plain_words(t)) for t in texts)
    for f in facts:
        for name, values in f[6].items():
            written.setdefault(name, []).extend(values)
            for value in values:
                kind = _hides_code(value, refs.setdefault(name, set()), indexes=indexes)
                if kind is not None:
                    hidden.add(name)
                if kind == "held":
                    held.add(name)
    split = any(re.search(r"\bIFS\b", text) for text in texts)
    for f in facts:  # `L=$(grep -n x $F | cut -d: -f1)` prints numbers only when F is set once, to a literal word
        for name, files in f[5].items():
            if split or any(
                v in hidden or len(written.get(v, [])) != 1 or not _LITERAL_WORD.fullmatch(written[v][0]) for v in files
            ):
                hidden.add(name)
    assigned: dict[str, list[str]] = {}
    for f in facts:
        for name, parts in f[4].items():
            assigned.setdefault(name, []).extend(parts)

    def reach(names: set[str]) -> set[str]:
        """``names`` and every name their values name, in turn: ``y=x; (( y ))`` reads x's value too, and so does
        ``y=$x; (( y ))``."""
        reached, todo = set(names), list(names)
        while todo:
            name = todo.pop()
            for other in {n for part in assigned.get(name, []) for n in _IDENTIFIER.findall(part)} | refs.get(
                name, set()
            ):
                if other not in reached:
                    reached.add(other)
                    todo.append(other)
        return reached

    reached, reached_again = reach(arith | again), reach(again)
    if held & reached or hidden & reached_again:
        return "held"
    if not (direct or hidden & reached):
        return None
    # `GREP_OPTIONS=--label=… ; x=$(grep -c …)`: the options put the code in the count, so this is the cause to name.
    return "held" if _names_grep_options(texts) else "unread"


# A plain reference in a value: `$x`, `${x}`; and the ones that are always a number (`$?`, `$#`, `$$`, `$!`, `${#x}`,
# `${#a[@]}`), with an indexed array's indices (`${!a[@]}`) unless the command declares an associative array.
_PLAIN_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_NUMBER_REF = re.compile(r"\$[?#$!]|\$\{#[A-Za-z_][A-Za-z0-9_]*(?:\[[@*]\])?\}|\$\{[?#$!]\}")
_INDEXES_REF = re.compile(r"\$\{![A-Za-z_][A-Za-z0-9_]*\[[@*]\]\}")


def _hides_code(value: str, refs: set[str], *, indexes: bool = True) -> str | None:
    """Whether the shell word ``value`` (an assignment's value as written) may hold code once the shell reads it
    again (:func:`_eval_sink`): ``"held"`` when it holds a literal ``$``, backtick or glob qualifier that runs code
    (``'a[$(…)]'``, ``$'a[\\x24(…)]'``, a piece ``x="a[${p}(…)]"`` joins into one, a process substitution,
    ``'*(e.…)'``); ``"unread"`` when the gate can't read it (a command's output but for a number) or it holds an
    expansion but for a plain ``$name``, which is added to ``refs`` for its own value to be judged, and a number
    (``$?``, ``${#x}``, and ``${!a[@]}`` when ``indexes``); else None."""
    parts = _value_parts(_ansi_c(value))
    if parts is None:
        return "unread"
    if _HELD_SUBSTITUTION.search("".join(parts)):
        return "held"
    plain, _files = _line_number_subs(value)
    refs.update(m[1] or m[2] for m in _PLAIN_REF.finditer(plain))
    rest = _NUMBER_REF.sub("", _PLAIN_REF.sub("", plain)).replace("$((", "").replace("$[", "")
    if indexes:
        rest = _INDEXES_REF.sub("", rest)
    return "unread" if re.search(r"\$(?![(\[]|$)", rest) else None


def _path_word_form(words: list[str]) -> str | None:
    """:data:`PATH_FORM` when a command word of ``words`` without a slash may be a program of the run's own: the
    command (any text the walk has read: a nested shell's too) changes PATH or zsh's ``path`` so that a folder the
    run can write, or one the gate can't work out, comes before the folder that holds the word
    (:func:`_path_keeps_git`), or ``hash`` or ``commands[…]`` points the word at such a file. Reserved words,
    builtins and the command's own functions are never looked up, unless the command turns one off."""
    if _env_alt_path(words):
        return PATH_FORM
    hashed: dict[str, str | None] = _STATE["hashed"]
    if any(_FLAGGED_TABLE_KEY.search(text) for text in _STATE["texts"]):
        hashed = {**hashed, _ANY_WORD: None}  # `commands[(e)ls]=…`: the parser drops the flag, so any word
    # A here-document that expands runs its `${PATH::=…}` and `$[PATH=…]` too: its body is read like a command.
    bodies = [body for body, expands in _STATE["bodies"] if expands and _PATH_WORD.search(body)]
    changed = bool(bodies) or any(_PATH_WORD.search(text) for text in _STATE["texts"])
    through_value = _arith_through_value(_STATE["texts"])
    if not changed and not hashed and not through_value:
        return None
    scanned: list[tuple[str, str]] | None = None
    shell_texts = 0
    allowed = {os.path.normpath(d) for d in (_STATE.get("run_path") or "").split(":") if d.startswith("/")}
    allowed |= set(_SAFE_PATH_DIRS)
    for i in _command_word_indexes(words):
        word = _unshield(words[i])
        if not word or "/" in word or _dynamic(word) or word == _UNKNOWN_READER or _ASSIGN_ANY.match(word):
            continue
        if scanned is None:
            # Quoted text is data, but for an assignment the shell still makes inside double quotes
            # (`"$a[PATH=5]"`, `"$((PATH=5))"`, `"${PATH::=x}"`): such a text is read as it is.
            scanned = [
                (text, text if _QUOTED_PATH_SET.search(text) and not _QUOTED_PATH_SET.search(masked) else masked)
                for text, masked in _scanned_texts()
            ]
            shell_texts = len(scanned)  # the rest are here-document bodies
            scanned += [(body, body) for body in bodies]
        off = any(_TURNS_NAMES_OFF.search(masked) for _text, masked in scanned)
        if not off and (word in _NOT_LOOKED_UP or word in _STATE["functions"]):
            continue
        if through_value:
            return PATH_FORM
        if word in hashed or _ANY_WORD in hashed:
            target = hashed.get(word)
            if target is None or not (os.path.dirname(target) in allowed or _run_cant_write(target)):
                return PATH_FORM
            continue  # the table names the file: PATH isn't searched
        if not changed:
            continue
        lone = sum(len(_PATH_SET.findall(masked)) for _text, masked in scanned) <= 1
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


def _note_table_writes(text: str) -> None:
    """A table entry set through a parameter expansion with a subscript, in a command's text as written (or an
    ``eval``'s, a ``sh -c``'s): ``${commands[x y]::=/x}``, ``${commands[x;y]::=/x}``, ``${BASH_CMDS["}]"]:=/x}``, any
    ``=`` after the ``[`` (:data:`_TABLE_EXPANSION`). In the text, as the walk splits such a subscript."""
    for expansion in _TABLE_EXPANSION.finditer(text):
        if not expansion["key"] or "=" in text[expansion.end() :]:
            _STATE["hashed"][_REBOUND if expansion["name"] in _NAME_TABLE_NAMES.split("|") else _ANY_WORD] = None


def _written_words(segment: str) -> list[str]:
    """A segment's command word and arguments as its text spells them, its redirects, keywords and leading
    assignments dropped: ``ty''peset``, ``\\local``, ``"y="$a`` stay as written, where the walk's words have them as
    ``typeset``, ``local``, ``y=$a``. The shell reads a reserved word or an assignment in the written text, before it
    drops the quotes, so only these words tell whether it does. A ``${…}``, ``$(…)``, backtick or quoted string is
    stepped over the way zsh does (:func:`_close_at`): a quote inside a ``${…}`` nests (``${1:-"a b"}`` is one word).
    Empty where the text can't be split as the shell would: one never closed, or a form zsh may end elsewhere."""
    text = _redirects(segment)[0]
    words: list[str] = []
    start, i, n = -1, 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\n":
            if start >= 0:
                words.append(text[start:i])
            start, i = -1, i + 1
            continue
        start = i if start < 0 else start
        inner = _opens(text, i, False)  # every `$` before a `{` opens one, `$${a b}` too, as zsh reads words
        if c == "\\":
            i += 2
        elif c == "'":
            i = _after_single(text, i)
        elif inner is None:
            i += 1
        else:
            end, odd = _close_at(text, *inner)
            if odd or end >= n:
                return []
            i = end + 1
    if i > n:  # a quote never closed, or a backslash at the end
        return []
    if start >= 0:
        words.append(text[start:])
    return list(itertools.dropwhile(lambda w: w in _KEYWORDS or _WRITTEN_ASSIGNMENT.match(w), words))


@functools.lru_cache(maxsize=8)
def _sets_word_splitting(command: str) -> bool:
    return _WORD_SPLITTING.search(command.lower().replace("_", "")) is not None


def _unsplit_declaration(segment: str) -> bool:
    """Whether each argument of a declaration (:data:`_DECLARERS`) stays one word though the shell fills some in,
    judged as written (:func:`_written_words`). The declaration must be bare: after ``builtin`` or any other lead-in,
    or spelled any other way (``'declare'``, ``ty''peset``, ``$D``), it is no reserved word, and its arguments split.
    Then an unquoted ``NAME=…`` is an assignment (``local x=$1``), but not ``"y="$a``, ``\\y=$a`` or ``y\\=$a``: those
    split, and a word such as ``BASH_CMDS[x]=/bin/sh`` they make is an argument of its own. zsh's ``$=``, ``${=`` and
    splitting options are refused for caution. An argument quoted whole stays one word too (:data:`_WRITTEN_STRING`)."""
    words = _written_words(segment)
    if not words or words[0] not in _DECLARERS or _sets_word_splitting(_STATE["command"]):
        return False
    return all(
        not ("$=" in w or "${=" in w)
        if _WRITTEN_ASSIGNMENT.match(w)
        else _WRITTEN_STRING.fullmatch(w) or not _FILLED_IN.search(_WRITTEN_LITERAL.sub("", w))
        for w in words[1:]
    )


def _past_lead_in(words: list[str]) -> list[str]:
    """``words`` from its command word on: past keywords, assignments, ``builtin`` and the like."""
    while words and (words[0] in _KEYWORDS or _ASSIGN_ANY.match(words[0]) or _program(words[0]) in _PREFIX):
        words = words[1:]
    return words


def _argument_head(words: list[str], segment: str) -> tuple[str, str] | None:
    """The command a segment before a ``(`` leaves open, as the gate reads it and as written: its arguments go on
    after the ``)`` of an array or a glob (``typeset q=(1) "y="$a``, ``hash q(N) x=/bin/sh``)."""
    words = _past_lead_in(words)
    head = _program(words[0]) if words else ""
    if head not in _NAME_BINDERS:
        return None
    return head, head if _written_words(segment)[:1] == [head] else "''"


def _record_hashed(words: list[str], segment: str = "") -> None:
    """The names a segment points at a file in the shell's command table: ``hash c=/x``, bash's ``hash -p /x c``
    and ``BASH_CMDS[c]=/x``, zsh's ``commands[c]=/x``. Each with the file, or None where the gate can't work it
    out. Aliases (``alias s=sqlite3``, zsh's ``alias -g``/``-s`` and its ``aliases``, ``galiases`` and ``saliases``
    tables, bash's BASH_ALIASES), zsh's ``functions`` table and ``enable -a``/bash's ``enable -f`` naming a builtin
    (aliases turned back on, builtins loaded from a file) are noted under :data:`_REBOUND`: they bind no command word
    the PATH check reads, but run_escape refuses them too. So are zsh's ``disable -r`` and bash's ``enable -n local``,
    after which the shell splits a bare declaration's value. ``segment``: the segment's text, as written."""

    def place(value: str) -> str | None:
        value = _unshield(value)
        return os.path.normpath(value) if value.startswith("/") and not _dynamic(value) else None

    for w in words:
        table = re.match(rf"(?:{_COMMAND_TABLE_NAMES})\[(.+?)\]\+?=", w)
        if table is not None:
            key = table[1].strip("\"'")
            # `commands[$k]=…`, `commands[(e)ls]=…`: a key the gate can't read, so any word (round 3 of #879)
            _STATE["hashed"][_ANY_WORD if _dynamic(key) or key.startswith("(") else key] = place(w[table.end() :])
        elif re.match(rf"(?:{_COMMAND_TABLE_NAMES})\+?=", w):
            # `commands=(ls tmp/ls)`, `BASH_CMDS=([x]=/bin/sh)`: entries the gate doesn't work out (review of #879)
            _STATE["hashed"][_ANY_WORD] = None
        elif re.match(rf"(?:{_NAME_TABLE_NAMES})(?:\[.*?\])?\+?=", w):
            _STATE["hashed"][_REBOUND] = None  # `aliases[s]=sqlite3`, `functions[s]=…`, `BASH_ALIASES=(…)`
    # `${(AA)commands::=s /x}`, `${aliases::=…}`, `${commands[ls]::=…}`: any entry. Over the whole segment, as the
    # walk splits an expansion at the spaces in its flags.
    _note_table_writes(" ".join(_unshield(w) for w in words))

    words = _past_lead_in(words)
    setter = bool(words) and (_PATH_SETTER.match(_program(words[0])) or _program(words[0]) in _TABLE_SETTERS)
    if setter and any(_TABLE_ARGUMENT.fullmatch(_unshield(a)) for a in words[1:]):
        # `set -A commands …`, `read -Aaliases`, `declare -A BASH_ALIASES`, zsh/stat's `zstat -H commands f`
        _STATE["hashed"][_ANY_WORD] = None
    head = _program(words[0]) if words else ""
    args = words[1:]
    filled = any(_FILLED_IN.search(_unshield(a)) for a in args)
    if head in _DECLARERS and (
        (head != "export" and any(_NAMEREF_OPTION.match(_unshield(a)) for a in args))
        or (filled and not _unsplit_declaration(segment))
    ):
        # `declare -n r=BASH_CMDS`, `local -gn r`, `declare -- -n r`, `declare -$o r`, `-$(echo n)`, and
        # `builtin declare y=$v` or `export "y="$v`, whose value may split into `-n` or `BASH_CMDS[x]=…`
        _STATE["hashed"][_ANY_WORD] = None
    if head == "disable" and any(not re.fullmatch(r"\w+", a) or a in _DECLARERS for a in map(_unshield, args)):
        # `disable -r typeset`, `disable -rm 'type*'`, `disable {-r,typeset}`: a reserved word may be gone, so the
        # text is no longer read as the gate reads it. `disable log`, a builtin by its plain name, is left alone.
        _STATE["hashed"][_REBOUND] = None
    if head not in ("hash", "enable", "alias"):
        return
    options = [_unshield(a) for a in args if re.match(r"[-+][^-]", _unshield(a))]
    operands = [_unshield(a) for a in args if not re.match(r"[-+]", _unshield(a))]
    if head == "alias":
        if any("=" in a or _dynamic(a) for a in operands):
            _STATE["hashed"][_REBOUND] = None  # `alias s=sqlite3`, `alias -g S=…`, `alias -s md=sh`, `alias $v`
        return
    if head == "enable":
        if operands and (filled or re.search("[af]", "".join(options))):
            _STATE["hashed"][_REBOUND] = None  # `enable -a s`, `enable -f ./x.so s`; bare `enable -a` lists
        if "n" in "".join(options) and any(a in _DECLARERS for a in operands):
            _STATE["hashed"][_REBOUND] = None  # bash's `enable -n local`: no assignment builtin any more
        return
    for k, a in enumerate(args):
        m = _ASSIGN_ANY.match(a)
        if m is not None:
            _STATE["hashed"][m[1]] = place(a[m.end() :])
        elif _FILLED_IN.search(_unshield(a)):
            # `hash $k=/x`, `hash $v`, `hash -$o /x c`, `hash {c=/x,d=/y}`: a binding built as the command runs
            _STATE["hashed"][_ANY_WORD] = None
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
                after = _unshield(stripped.words[1]) if len(stripped.words) > 1 else ""
                if raw_read.fold(after) in _GIT_KNOWN_SUBCOMMANDS:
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
        placed = folder.startswith(("/", "~", MATCH, MATCH_FOLDER))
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
    """``~+`` is ``$PWD`` and ``~-`` is ``$OLDPWD`` (bash and zsh), not a user named ``+`` or ``-``. An entry of the
    pushd stack (``~1``, ``~+1``, ``~-1``, zsh's ``$dirstack[1]``, bash's ``${DIRSTACK[1]}``) is
    :data:`STACK_FOLDER`, a folder the gate doesn't place (review of #1046)."""
    word = _STACK_WORD.sub(STACK_FOLDER, word, count=1)
    if _STATE["named_dirs"]:  # `hash -d k=knowledge-base; cat ~k/n.md` (review of #1046, round 3)
        word = re.sub(r"^~[A-Za-z_][\w.-]*(?=/|$)", STACK_FOLDER, word, count=1)
    return re.sub(r"^~([+-])(?=/|$)", lambda m: "$PWD" if m[1] == "+" else "$OLDPWD", word)


# An entry of the pushd stack at a word's start: `~1`, `~+1`, `~-1`, `$dirstack[1]`, `${dirstack[1]}`, `${DIRSTACK[1]}`.
_STACK_WORD = re.compile(r"^(?:~[+-]?[0-9]+|\$\{?(?:dirstack|DIRSTACK)\[[^\]]*\]\}?)(?=/|$)")
# What a read word's stack entry becomes: a variable nothing sets (unresolved), a folder for _unplaced_tail.
STACK_FOLDER = "$__scout_stack__"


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
    stacked = _stack_dest(rest[0], cwd, oldpwd) if rest else None
    if stacked is not None:
        return stacked
    # `$(pwd)`, `$(pwd -P)` and `$PWD` are the folder it is in (an -execdir command's own: review of #855,
    # round 4), not the hook's.
    word = _PWD_SUBST.sub("$PWD", rest[0]) if rest else "~"
    dest = _put_pwd(_substitute(word)[0], cwd, oldpwd) if rest else "~"
    if dest == "-":
        # The shell's $OLDPWD before the command's first `cd` isn't the gate's to know: a previous call's folder.
        return UNPLACED_CWD if oldpwd is None else oldpwd
    if dest.startswith("~") and dest != "~" and not dest.startswith("~/"):
        return UNPLACED_CWD  # `~+`, `~-`, `~1`, a named folder
    return _into(cwd, dest)


def _stack_dest(word: str, cwd: str, oldpwd: str | None) -> str | None:
    """Where a ``cd`` to ``~+``/``~-`` (``$PWD``/``$OLDPWD``, alone or with a path after them) lands, as
    :func:`_into` keeps it: from the folder itself, not joined to ``cwd`` as a relative word is. ``~-`` before the
    command's own first ``cd`` is a folder the gate can't place (:data:`UNPLACED_CWD`). None for any other word."""
    if _STACK_WORD.match(word):
        return UNPLACED_CWD  # `cd ~1`, `cd ~-2`: an entry of the stack, whose order is the shell's
    m = re.match(r"~([+-])(?:/|$)", word)
    if m is None:
        return None
    base = cwd if m[1] == "+" else oldpwd
    if base is None:
        return UNPLACED_CWD
    rest = word[3:]
    return _into(base, rest) if rest else base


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
    if name in ("rm", "grm", "rmdir", "grmdir", "unlink", "trash"):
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
    if not args and words[0] == "pushd" and stack:
        return stack[-1], [cwd, *seen]  # bash's and zsh's: it swaps the folder with the stack's top
    if not args:
        return landed, ([] if words[0] != "pushd" else [cwd, *seen])
    if len(args) > 1 or odd:
        swapped = _swapped(cwd, args[0], args[1]) if len(args) == 2 and not odd else None
        return landed, [cwd, *([swapped] if swapped else [])]
    if dest == "-":
        # bash refuses it while $OLDPWD is unset; the one the gate doesn't know (None) may be.
        if oldpwd is None or oldpwd == UNPLACED_CWD or (oldpwd and not _folder_there(oldpwd)):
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
        # (`/dev//stdin`, `d=/dev; source "$d/stdin"`, `source -- /dev/stdin` too)
        operand = words[2] if words[1] == "--" and len(words) > 2 else words[1]
        values = [operand, *_substitute(operand)]
        return _positional_word(operand) or any(map(_stdin_named, values)) or any(map(_may_glob_device, values))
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
    ``/dev/null``). Each way the shell may read its options counts (:func:`_shell_readings`): zsh's
    ``-oshwordsplit`` names an option, and holds no ``-s``. A word the gate can't read there is
    :func:`_shell_programs`' to refuse."""
    for reading in _shell_readings(args, shell):
        i = reading.at
        if reading.command:
            continue
        if reading.stdin or i >= len(args):
            return i
        if any(map(_stdin_named, [args[i], *_substitute(args[i])])):
            return i + 1  # `sh /dev/stdin a b`, `sh /dev//stdin`, `d=/dev; sh "$d/stdin"`: the arguments follow it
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


def _program_env(words: list[str]) -> dict[str, list[str]]:
    """The variables a copy or extract program takes options from (scout.kb.other_reads.ENV_NAMES: UNZIP,
    TAR_OPTIONS, RSYNC_PARTIAL_DIR, …) that this call set, each with every value it may hold: on the command
    itself (``UNZIP='-d ~' unzip``, ``env UNZIP=… unzip``) or earlier (``export UNZIP=…; unzip``). One set earlier
    counts whether or not it was exported: the gate doesn't follow which names are."""
    from scout.kb import raw_read
    from scout.kb.other_reads import ENV_NAMES

    env = {name: list(values) for name in ENV_NAMES if (values := _STATE["vars"].get(name))}
    for name, value in raw_read._strip(words).assignments:
        if name in ENV_NAMES:
            env[name] = _substitute(value)
    for name in _unfollowed_env_names(words):  # `UNZIP+=… unzip`, `unzip ${UNZIP:=…}`: a value it can't read
        env[name] = [SUBST]
    return env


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
    # The option variables the call set (UNZIP, TAR_OPTIONS, …) reach each command it runs, past any runner.
    env = _program_env(words) if found is None else {}
    for command, files, folder in [] if found else _run_commands(words, cwd, fed):
        found = _command_write_form(command, files, folder, guess=guess, env=env)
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


def _command_write_form(
    words: list[str],
    targets: list[str],
    cwd: str,
    *,
    guess: bool = False,
    env: dict[str, list[str]] | None = None,
) -> str | None:
    """Whether the command ``words`` (its program first), run in ``cwd``, or a write of ``targets`` writes what
    decides which checks run. A copy or extract program writes where :func:`scout.kb.other_reads.copy_writes`
    says: files; folders it may write anywhere below (an extract's, ditto's target), judged as :data:`TREE` (one
    that is, holds or is inside a protected path or a repository's git dir is a protected write); and split's
    prefixes, as :data:`PREFIX`. ``env``: the option variables its call set (:func:`_program_env`)."""
    from scout.kb import hook_paths
    from scout.kb.other_reads import EVERYWHERE, backup_writes, copy_writes, ssh_writes

    written = list(targets)
    removed: list[str] = []
    linked: list[str] = []
    inside_only: list[str] = []  # ln -n's place inside a real folder
    stored: list[str] = []  # a symlink's target operands: judged as spelled only
    trees: list[str] = []
    follows: list[str] = []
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
        copied = copy_writes(name, args, guess=guess, env=env)
        if copied is not None:
            written += copied.files
            copied_files += copied.files
            trees += copied.trees
            follows += copied.follows
            prefixes += copied.stems
            # zip -m, rsync --remove-source-files, 7z -sdel, tar --remove-files: its sources go, as rm's do.
            removed += copied.removed
            copied_files += copied.removed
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
    if follows:
        # `ditto -x` writes through the folder links in its target. The gate reads the links there now
        # (FOLLOWS), so one a step before it in this command may make is one it can't see: denied, whatever
        # folder that step names (`tar -xf links.tar -C S && ditto -x -k b.zip S`: review of #842, F7).
        if _STATE["link_maker_ran"]:
            from scout.kb.hook_paths import LINKS_UNSEEN

            return LINKS_UNSEEN
        if not guess:
            # 1: seen in the command's own walk; 2: inside a nested one (`$( )`, `sh -c`, `<( )`), which may still be
            # running when what follows it starts.
            _STATE["ditto_followed"] = max(_STATE["ditto_followed"], 2 if _STATE["walks_open"] > 1 else 1)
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
        trees_gone = [t for t in trees if t not in gone]
        below = list(dict.fromkeys(t for t in trees_gone if t not in follows))
        link_trees = list(dict.fromkeys(t for t in trees_gone if t in follows))  # ditto -x: its links are followed
        written_only = list(
            dict.fromkeys(p for p in written if p not in gone and p not in trees_gone and p not in linked)
        )
        kinds: tuple[tuple[list[str], WriteKind, str], ...] = (
            (written_only, False, cwd), (linked, False, cwd), (inside_only, False, cwd), (gone, True, cwd),
            (below, TREE, cwd), (link_trees, FOLLOWS, cwd), (prefixes, PREFIX, cwd),
            (through[False], False, ""), (through["ln"], False, ""),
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


# Commands that make no symlink and no folder with one in it: after only these, a `ditto -x` later in the same
# command finds the links the gate saw. Every other command (an extract, a copy, ln, mv, an interpreter, a loop
# whose body runs again, a program the gate doesn't know) may have made one. None of these runs another program:
# grep (ugrep in a run, with --filter) and sort (--compress-program) do, so they aren't here (review of #876, F2).
_MAKES_NO_LINK = {
    "cd", "pushd", "popd", "mkdir", "gmkdir", "echo", "printf", "test", "[", "[[", "]]", "true", "false", ":", "pwd",
    "ls", "set", "export", "unset", "cat", "head", "tail", "wc", "tee", "tr", "cut", "sleep", "date",
    "rm", "rmdir", "touch", "fi", "then", "else", "}",
}  # fmt: skip
_LINK_FREE_KEYWORDS = {"{", "!", "if", "then", "elif", "else"}
# A word that sets where the shell finds a command (`PATH=S/bin cat`, `export PATH=…`, zsh's `path=(…)`, `fpath`).
_SETS_PATH = re.compile(r"path\+?=", re.IGNORECASE)


def _makes_no_link(words: list[str]) -> bool:
    """Whether the segment ``words`` runs only a command of :data:`_MAKES_NO_LINK` (or none: an assignment). The
    command is counted by its bare name only: one written with a folder (``S/bin/cat``, ``./echo``, ``command
    S/bin/ls``) is whatever file is there, and so is a bare one after a word that sets PATH (review of #876, F1)."""
    if any(_SETS_PATH.search(w) for w in words):
        return False
    while words and (
        _ASSIGN.match(words[0]) or words[0] in _LINK_FREE_KEYWORDS or ("/" not in words[0] and words[0] in _PREFIX)
    ):
        words = words[1:]
    return not words or words[0] in _MAKES_NO_LINK


# Text in which a `;` may not end what a `ditto -x` before it started: a compound command (its `;` sits inside
# it at no paren or brace depth: `ditto … | if true; then tar …; fi`), or a function or alias, whose body runs
# where it is called. Read on the raw text, quoted words too: a match only keeps the rule on.
# Or a `{` that isn't a parameter's (`${x}`): a group the walk's brace count may not have seen (re-review of #876).
_NO_SEQUENCE_POINT = re.compile(
    r"\b(?:if|case|for|foreach|while|until|repeat|select|trap|function|coproc|alias|always)\b|\(\)|(?<!\$)\{"
)
# zsh's reserved words that go before a command and leave what follows one, a `{ … }` group or an `if` included.
# Not `command`, `builtin`, `noglob`, `exec` or `-`: after those a `{`, `if` or `fi` is a program's name
# (`command {; echo after` runs echo), so counting it as an opener or closer misplaces what follows (re-review of
# #876: a refused `cd x &&` never released, a `mkdir` in a branch that may not run taken as made).
_PRECOMMAND_WORDS = {"time", "nocorrect"}


def _links_may_race() -> bool:
    """Whether a `ditto -x` judged earlier in the command may still be running when the next segment starts: one
    seen inside a nested walk (`: <(ditto -x b.zip S); tar …`), or one in the command's own walk with a pipe since
    (`ditto -x b.zip S | { cat | cat; tar -xf l.tar -C S; }`, `(ditto -x b.zip S) | tar …`), or asked from a nested
    walk (`ditto -x b.zip S | echo $(tar …)`). Asked before the segment is judged, so a `ditto -x` doesn't race
    itself (re-review of #876)."""
    seen = _STATE["ditto_followed"]
    return seen == 2 or (seen == 1 and (_STATE["pipe_since_ditto"] or _STATE["walks_open"] > 1))


def _links_passed(op: str, command: str, paren_depth: int, brace_depth: int) -> None:
    """Note the operator ``op`` before a segment, for :func:`_links_may_race`: a pipe after a `ditto -x`, or the
    one place the extract is surely over: a `;`, newline, `&&` or `||` of the command's own walk, at no paren or
    brace depth, in a text with no compound command, function or alias (:data:`_NO_SEQUENCE_POINT`). Anywhere
    else the flag stays, so the rule fails closed (`ditto -x … out; ls out | sed -n 1,5p` passes; the same inside
    an `if` is refused)."""
    if not _STATE["ditto_followed"]:
        return
    if op in ("|", "|&"):
        _STATE["pipe_since_ditto"] = True
    elif (
        op in (";", "\n", "&&", "||")
        and _STATE["ditto_followed"] == 1
        and _STATE["walks_open"] == 1
        and paren_depth == 0
        and brace_depth == 0
        and not _NO_SEQUENCE_POINT.search(command)
    ):
        _STATE.update(ditto_followed=0, pipe_since_ditto=False)


def _links_race(words: list[str], may_race: bool) -> str | None:
    """LINKS_UNSEEN for a segment that may run beside a `ditto -x` earlier in the command (``may_race``:
    :func:`_links_may_race`, asked before the segment was judged), unless it makes no link: it may make the link
    the extract follows (`ditto -x b.zip S | tar -xf l.tar -C S`)."""
    if may_race and not _makes_no_link(words):
        from scout.kb.hook_paths import LINKS_UNSEEN

        return LINKS_UNSEEN
    return None


def _tee_segment(segment: str | None) -> bool:
    """Whether ``segment`` runs ``tee``, which copies its stdin into each file it names (``| tee >(sh)``)."""
    words = _tokens(_redirects(segment)[0]) if segment else []
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS or _program(words[0]) in _PREFIX):
        words = words[1:]
    return bool(words) and _program(words[0]) == "tee"


# How many of a command's nested scripts are judged by both shells' readings.
_MAX_SECOND = 16
# What a script changes for the commands after it, each change in place of the one before: a second reading starts
# from what the first did and leaves the first's, as the shell runs one of them (bash's are the second walk's of all).
_LEFT_BY_A_SCRIPT = ("vars", "words", "hashed", "made", "gone", "mktemps")


def _run_escape(
    command: str,
    depth: int,
    *,
    split: bool = True,
    arith: bool = False,
    stdin: str | None = None,
    folders: Sequence[tuple[str, str | None]] = (),
    stack: Sequence[str] = (),
    script: bool = True,
) -> str | None:
    """:func:`_run_escape_walk`, counted: a walk knows whether it is the command's own or one nested in it.
    ``script``: the text is a script of its own (``sh -c``'s, ``eval``'s), not part of one (a substitution's command):
    where zsh and bash 3.2 end a ``$(…)`` in it at different places it is judged as each reads it, whichever shell
    runs the command around it. Past :data:`_MAX_SECOND` of those the command is refused, as each may hold others.
    ``stdin``: what the code reads on its stdin when it runs with the caller's (a function's body, ``sh -c``'s
    script, ``eval``'s words, a wrapped command, in a pipeline's later member): each of its commands with no pipe of
    its own reads it (``printf 'cat x' | f`` with ``f() { true; sh; }`` runs ``cat x``). ``folders``: the folders
    it may start in, the first the likeliest (a substitution after a `cd` the shell may have refused): one walk
    judges each segment from each, as a walk does after a refused `cd` of its own, so nested substitutions cost
    each folder once, not once per folder per level. Each comes with its ``$OLDPWD`` and ``stack`` is the pushd
    stack, so `cd -` and `popd` in the code go where the caller's would. They are given, not written into the text
    as a `cd`: a folder the gate can't place stays one (a quoted placeholder would be a folder that isn't there)."""
    _STATE["walks_open"] += 1
    caller = (_STATE["seg_stdin"], _STATE["seg_cwd"], _STATE["seg_oldpwd"], _STATE["seg_stack"])
    _STATE["walk_stdin"], _STATE["walk_folders"], _STATE["walk_stack"] = stdin, list(folders), list(stack)
    outer, _STATE["differs"] = _STATE["differs"], _STATE["differs"] and not script
    before = {key: _STATE[key].copy() for key in _LEFT_BY_A_SCRIPT} if script and depth else {}
    try:
        found = _run_escape_walk(command, depth, split=split, arith=arith)
        if script and depth and _STATE["differs"] and found in (None, "detach"):
            _STATE["second"] += 1
            if _STATE["second"] > _MAX_SECOND:
                _STATE["capped"] = True
                return found
            _STATE["walk_stdin"], _STATE["walk_folders"], _STATE["walk_stack"] = stdin, list(folders), list(stack)
            left = {key: _STATE[key] for key in before}
            texts = list(_STATE["texts"])
            _STATE.update(before, bash=not _STATE["bash"])
            try:
                found = _merge([found, _run_escape_walk(command, depth, split=split, arith=arith)])
            finally:
                more = [text for text in _STATE["texts"][len(texts) :] if text not in texts]
                _STATE.update(left, texts=texts + more, bash=not _STATE["bash"])
        return found
    finally:
        _STATE["differs"] = _STATE["differs"] or outer
        _STATE["walks_open"] -= 1
        _STATE["seg_stdin"], _STATE["seg_cwd"], _STATE["seg_oldpwd"], _STATE["seg_stack"] = caller


def _seg_folders() -> tuple[list[tuple[str, str | None]], list[str]]:
    """Where code the same shell runs (``eval``, a function's body) starts, for :func:`_run_escape`'s ``folders``
    and ``stack``: the segment's folder, its ``$OLDPWD`` and its pushd stack. A child shell, ``sh -c``, starts with
    no stack and an ``$OLDPWD`` of its own: :func:`_child_escape`."""
    cwd, oldpwd = _STATE["seg_cwd"], _STATE["seg_oldpwd"]
    folders = [(cwd, oldpwd)] if cwd or oldpwd is not None else []
    return folders, list(_STATE["seg_stack"])


def _child_folders(cwd: str) -> list[tuple[str, str | None]]:
    """Where a child shell (``sh -c``, ``| sh``, a wrapped shell) starts, for :func:`_run_escape`'s ``folders``: in
    ``cwd``, with ``$OLDPWD`` either there (zsh sets it to the folder it starts in) or the caller's (zsh exports
    it, and dash, ksh and a newer bash keep it: their ``cd -`` goes back to the caller's folder; review of #1046,
    round 3). A folder the gate can't place may be the one the caller's ``cd`` left (``cd "$(pwd)"``), so that one
    is a start too, as :func:`_run_escape_walk` adds the session's."""
    old = _STATE["seg_oldpwd"]
    folders: list[tuple[str, str | None]] = [(cwd, cwd)] if old == cwd else [(cwd, cwd), (cwd, old)]
    if re.search(r"[$`]", cwd) and old is not None and not re.search(r"[$`]", old) and old != cwd:
        folders.append((old, old))
    return folders


def _child_escape(text: str, depth: int, cwd: str, *, stdin: str | None = None) -> str | None:
    """:func:`_run_escape` for a child shell's code, from :func:`_child_folders`, in one walk: its own ``$OLDPWD``
    and the caller's, which its text, its stdin or a variable it inherits may also hold, expanded first
    (``printf "cat $OLDPWD/x" | sh``, ``export o=$OLDPWD; sh -c 'cat $o/x'``: review of #1046, B1 and round 3)."""
    return _run_escape(text, depth, stdin=stdin, folders=_child_folders(cwd))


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
# Denied always: a name `hash`, bash's `hash -p` or zsh's `commands` table binds to a file (run_escape).
TABLE_WORD = "a name bound by hash, a command table or a nameref"
# Each segment of the last run_escape whose command word the gate filled in, as it then reads (`x=grep; $x -r a .`
# is `grep -r a .`), for the gate's text check (scout.kb.raw_read), which reads programs by name too.
RESOLVED: list[str] = []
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
# What the shell may make no word, or several, of: an expansion, a pattern or a brace list (_shifted_variants).
_EXPANDS = re.compile(r"[$`*?\[{#^~]")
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
# The words that open and close a compound command, whose inner commands may not run. zsh's `foreach x (…) …; end`
# is a loop its `end` closes.
_OPENERS = {"if", "case", "for", "foreach", "while", "until", "select", "repeat"}
_CLOSERS = {"fi", "esac", "done", "end"}
_COMPOUND_WORDS = _OPENERS | _CLOSERS | {"{", "}", "!", "then", "elif", "else", "do"}
# Words a command can follow that aren't programs: zsh's `} always {`, `coproc`, a closing brace.
_HEAD_WORDS = {"}", "always", "coproc"}
# The words a `case` may follow in its segment (`! case …`, `then case …`, `{ case …`, `if case …`).
_CASE_LEAD = frozenset({"!", "{", "then", "do", "else", "elif", "if", "while", "until", "time", "nocorrect", "coproc"})
# A short-form loop's opening, up to its word list's `(` (`for i (…)`, `foreach x (…)`, `select s (…)`), as the
# command's own first words: matched against the text since the last separator.
_WORD_LIST_OPENER = re.compile(  # ASCII names, as zsh's C locale reads them (review of #1036, round 19)
    r"\s*(?:(?:then|do|else|elif|if|while|until|time|!|\{)\s+)*(?:for|foreach|select)(?:\s+(?!in(?![\w]))[A-Za-z_]\w*)+\s*",
    re.ASCII,
)


def _opens_word_list(text: str) -> bool:
    """Whether a ``(`` right after ``text`` (quotes masked) opens a short-form loop's word list: the command it is
    in starts with ``for NAME``, ``foreach NAME`` or ``select NAME``, past any reserved words."""
    return _WORD_LIST_OPENER.fullmatch(re.split(r"[;&|\n(){}`]", text)[-1]) is not None


class _CaseRoles(NamedTuple):
    """What :func:`_case_roles` finds, by segment: its words are a case pattern list's (``pattern``), the operator
    before it is a pattern list's ``(``, ``|`` or ``)`` (``neutral``), or it is the ``}`` that closes zsh's
    ``case x { … }`` (``brace_close``)."""

    pattern: list[bool]
    neutral: list[bool]
    brace_close: list[bool]


def _case_roles(segments: list[tuple[str, str]]) -> _CaseRoles:
    """Which of ``segments`` (:func:`_segments_with_ops`) are a ``case``'s pattern lists, as zsh reads them (checked
    in /bin/zsh 5.9): after ``in`` (or zsh's ``{``) and after each ``;;``, ``;&`` or ``;|``, the words up to the
    ``)`` are patterns, whatever they spell (``(esac)``, ``x|done)``, ``({)``), and their ``(``, ``|`` and ``)``
    are no subshell and no pipe. Only an unparenthesised first word ``esac`` (``}`` for the brace form) there
    closes the ``case``; in a branch's body a command ``esac`` does. Without this the walk took ``(esac)`` for the
    closing word, ended the pipeline member early, and a shell later in the branch read no pipe
    (``echo 'cat …' | case x in (esac) :;; x) sh;; esac``). One pass, nested cases on a stack."""
    n = len(segments)
    pattern, neutral, brace_close = [False] * n, [False] * n, [False] * n
    # Each open case: its mode ("in": waiting for `in`, "start": a pattern list or the closing word next, "list":
    # more patterns after a `|`, "body": a branch's commands), whether it is the brace form, and the brace groups
    # open in its branch (the brace form's `}` closes it only outside them).
    stack: list[list[Any]] = []
    for k, (segment, op) in enumerate(segments):
        words = _mask_quoted(segment).split()
        nxt = segments[k + 1][1] if k + 1 < n else ""
        top = stack[-1] if stack else None
        if top is not None and top[0] == "body":
            # `;;` is `("", ";")` then this one at ";"; `;|` the same at "|"; `;&` leaves its `&` on this segment.
            ended = k > 0 and segments[k - 1] == ("", ";") and op in (";", "|")
            if op == ";" and segment.startswith("&") and not segment.startswith("&&"):
                words = _mask_quoted(segment[1:]).split()  # `;&`, not `; &>f cmd`: the `&` is glued to the `;`
                ended = True
            if ended:
                top[0], top[2] = "start", 0
                neutral[k] = op == "|"
        if top is not None and top[0] == "in":
            if not words:
                continue
            if words[0] in ("in", "{"):
                top[0], top[1] = "start", words[0] == "{"
                words = words[1:]
                if not words:
                    continue
            else:
                stack.pop()  # not a case zsh reads: let the walk's own rules have it
                top = stack[-1] if stack else None
        if top is not None and top[0] in ("start", "list"):
            if top[0] == "start" and op != "(" and not words:
                pattern[k] = True  # a line break or `;;`'s empty half, no command: the list is still to come
                continue
            if top[0] == "start" and op != "(" and words[0] == ("}" if top[1] else "esac"):
                stack.pop()
                brace_close[k] = top[1]
                continue
            pattern[k] = True
            neutral[k] = neutral[k] or op in ("(", "|")
            if nxt == "|":
                top[0] = "list"
            else:
                top[0] = "body"
                if nxt == ")":
                    neutral[k + 1] = True
            continue
        at = 0
        while at < len(words) and words[at] in _CASE_LEAD:
            at += 1
        head = words[at] if at < len(words) else ""
        if top is not None and top[0] == "body":
            if top[1]:
                top[2] += words[:at].count("{") - words[:at].count("}")
                if head == "}" and top[2] <= 0 and words[:at].count("{") == 0:
                    stack.pop()
                    brace_close[k] = True
                    continue
                top[2] -= head == "}"
            elif head == "esac":
                stack.pop()
                continue
        if head != "case":
            continue
        stack.append(["in", False, 0])
        rest = words[at + 2 :]  # past the word it matches
        if not rest:
            continue
        if rest[0] not in ("in", "{"):
            stack.pop()
            continue
        stack[-1][0], stack[-1][1] = "start", rest[0] == "{"
        rest = rest[1:]
        if not rest:
            continue
        if rest[0] == ("}" if stack[-1][1] else "esac"):
            stack.pop()  # `case x in esac`
            continue
        # The first patterns are this segment's own words (`case x in x|y) …`): what follows them is the list's.
        if nxt == "|":
            stack[-1][0] = "list"
        else:
            stack[-1][0] = "body"
            if nxt == ")":
                neutral[k + 1] = True
    return _CaseRoles(pattern, neutral, brace_close)


# Function definitions the gate can't take a body from (`f() cmd`, `f g () {…}`, `function f g {…}`): each name
# is a program it can't read (_STATE["aliased"]).
_NAMES_DEFINED = re.compile(
    r"(?:^|(?<=[;&|\n(){}]))\s*(?:(?:then|do|else)\s+)*"
    r"(?:function((?:\s+[^\s(){};&|<>]+)+)\s*(?:\(\s*\))?\s*(\{)?"
    r"|((?:[^\s(){};&|<>$`=]+\s+)*[^\s(){};&|<>$`=]+)\s*\(\s*\)\s*(\{)?)"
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
    and for ``find``, the word after each ``-exec`` (or ``-execdir``, ``-ok``, ``-okdir``), and what it runs in turn
    (``-exec nice env A=1 rg … \\;``)."""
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
            for j in range(i + 1, n - 1):
                if words[j] in _FIND_EXEC:
                    for ends in ((";",), (";", "\\;")):  # a quoted `'\\;'` is an argument, or ends the command
                        end = next((k for k in range(j + 1, n) if words[k] in ends), n)
                        inner = (j + 1 + k for k in _command_word_indexes(words[j + 1 : end]))
                        out += [k for k in (j + 1, *inner) if k not in out]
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


def _exec_end(args: list[str], at: int, *, exact: bool = False, quoted: bool = False) -> int:
    """Where the find command starting at ``args[at]`` ends: its `;` (macOS find ends one at any word that starts
    with `;`: `';x'`; bfs and GNU find only at `;` itself, ``exact``), or a `+` right after `{}`; past the end when
    there is none. A quoted `'\\;'` is an argument like any other (review of #1036, round 23), or with ``quoted`` an
    end too."""
    end = at
    while end < len(args) and not (args[end] == ";" if exact else args[end].startswith(";")):
        if quoted and args[end] == "\\;":
            break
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
    """:func:`_find_commands_read`, where a quoted ``'\\;'`` is a command's argument, as find reads it, and where it
    ends one, so that what either reading refuses is refused."""
    commands, files = _find_commands_read(args, cwd, quoted=False)
    if "\\;" in args:
        more, also = _find_commands_read(args, cwd, quoted=True)
        commands, files = [*commands, *more], list(dict.fromkeys([*files, *also]))
    return commands, files


def _find_commands_read(args: list[str], cwd: str, *, quoted: bool) -> tuple[list[tuple[list[str], str]], list[str]]:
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
            end = _exec_end(args, i, quoted=quoted)
            spans.append((a, i, end))
            if args[end : end + 1] not in ([], [";"], ["+"]):
                spans.append((a, i, _exec_end(args, i, exact=True)))  # `';x'`: the end for one find, not another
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
                spans.append((args[k], k + 1, _exec_end(args, k + 1, quoted=quoted)))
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
    """:func:`_fd_commands_read`, where only a whole `;` ends a command, and where a quoted ``'\\;'`` or a word that
    starts with `;` does too."""
    commands, files = _fd_commands_read(args, cwd, quoted=False)
    if any(a == "\\;" or (a.startswith(";") and a != ";") for a in args):
        commands = [*commands, *_fd_commands_read(args, cwd, quoted=True)[0]]
    return commands, files


def _fd_commands_read(args: list[str], cwd: str, *, quoted: bool) -> tuple[list[tuple[list[str], str]], list[str]]:
    """The commands an ``fd args`` runs (``-x``/``-X``, up to a `;`), each match's placeholders (``{}``, ``{.}``,
    ``{/}``, ``{/.}``: the match; ``{//}``: its folder) as :func:`_find_commands` puts them. Its pattern is a
    regex the gate doesn't read: any path below a starting point may match."""
    from scout.kb import raw_read

    split: list[str] = []
    for a in args:  # `-Hx cmd`, `-xcmd`, `--exec=cmd`: the action a word of its own, then the command's first
        glued = re.fullmatch(r"(?:--exec(?:-batch)?=|-[^xX]*[xX]=?)(.*)", a, re.DOTALL)
        if a not in _FD_EXEC and glued is not None and raw_read._fd_exec_starts(a):
            split += ["-x", *([glued[1]] if glued[1] else [])]
        else:
            split.append(a)
    args = split
    i, n = 0, len(args)
    plain: list[str] = []
    spans: list[tuple[int, int]] = []
    maxdepth: int | None = None
    while i < n:
        a = args[i]
        i += 1
        if a in _FD_EXEC:
            end = i
            while end < n and args[end] != ";" and not (quoted and (args[end][0:1] == ";" or args[end] == "\\;")):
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
            texts = [t + v for t in texts for v in values]
            if len(texts) > MAX_CHECKED_PATHS:
                return "computed", []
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
    if head == "set":  # `set -- 5 cat`: what `$1` and `$@` are from here on (scout.kb.runner_words)
        given = args
        while given and given[0].startswith(("-", "+")):
            done = given[0] in ("-", "--")
            given = given[2 if given[0].endswith("o") else 1 :]
            if done:
                break
        if given:
            _STATE["args"] = [*_STATE["args"], (given, True)]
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


def _assigned_names(words: list[str]) -> list[str]:
    """The names a segment that only assigns gives values to (``X=5 Y=6``), else none."""
    found = [_ASSIGN_ANY.match(w) for w in words]
    return [m[1] for m in found if m is not None] if all(found) else []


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


def _sources_file(words: list[str]) -> bool:
    """Whether a segment's words run ``.`` or ``source`` (past keywords and assignments)."""
    while words and (words[0] in _KEYWORDS or _ASSIGN_ANY.match(words[0])):
        words = words[1:]
    return bool(words) and _program(words[0]) in (".", "source")


def _after_segment(words: list[str], segment: str = "") -> None:
    """What a segment changes about the names that follow it: after ``.``, ``source`` or ``autoload`` the shell
    may hold any variable or function, so every variable is "computed" and every program may be a function
    (_STATE["sourced"]); ``hash c=…``, ``alias c=…``, ``commands[c]=…``, ``functions -c f c`` make c a program
    the gate can't read (_STATE["aliased"])."""
    _record_hashed(words, segment)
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
        if _STATE["env_reader"] is not None and _STATE["late_source"] is None:
            _STATE["late_source"] = _STATE["env_reader"]  # judged by the outer walk, if anything may run again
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


def _inner_starts(words: list[str]) -> list[int]:
    """Where a second command starts inside one segment's words: after a closing brace, zsh's ``always`` or an
    opening brace past the first command (``{ true } always { cat x }``), and, in zsh's short ``for i (1 2) cmd``
    and ``foreach x (1 2) cmd; end`` (its list written out by _zsh_groups), at each word after the name, since the
    list's end is lost."""
    first = next((k for k, w in enumerate(words) if w not in _KEYWORDS), len(words))
    out = {j for j in range(first + 1, len(words)) if words[j - 1] in ("}", "always", "{") and words[j] != "}"}
    loop = words[first : first + 1] in (["for"], ["foreach"], ["select"])
    if loop and len(words) > first + 2 and words[first + 2] != "in":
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
        if words[i] in _STATE["paren_words"]:
            # A glob group or qualifier may rewrite a command's name, and filling it in hides that (`=rg(:t)`,
            # `${X}x(:s/x//)`): the command fails closed (round 22 of #1036).
            _STATE["unparsed"] = True
        verdict = _word_verdict(words[i], literal[i])
        if _STATE["named"]:  # judged by what it is given: as operands, and after `nohup` as a command too
            if _program(words[i]).removeprefix("g") in _DETACH:
                verdict = [[_UNKNOWN_READER], []]
            elif isinstance(verdict, str):
                verdict = [[_UNKNOWN_READER]]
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


def _shifted_variants(
    variants: list[tuple[list[str], list[str]]], segment: str = "", depth: int = 1
) -> str | list[tuple[list[str], list[str]]]:
    """``variants`` (:func:`_command_word_variants`) once more for each other way the shell may read the words between
    a runner and its program (``X=; nice -n $X 5 cat n`` runs cat: :mod:`scout.kb.runner_words`), their command words
    filled in; or the form the first that can't be is denied as. ``segment``: the text they come from, for its quotes;
    a variable set for sure is so only to the command's own walk (``depth`` 0), not to a child shell."""
    from scout.kb import runner_words

    if (
        "<" in segment
        and runner_words.NUMBER_GLOB.search(_mask_quoted(segment))
        and any(runner_words.runs_a_word(words) for words, _literal in variants)
    ):
        return denied_word("glob")  # zsh's `nice -n <1-9> 5 cat n`: the tokenizer read `<1-9` and `> 5`
    if not any(_EXPANDS.search(w) or not w for _words, literal in variants for w in literal):
        return []
    quoted = runner_words.whole_quoted(segment)
    out: list[tuple[list[str], list[str]]] = []
    for words, literal in variants:
        found = runner_words.readings(words, literal, quoted=quoted, sure={} if depth else _STATE["sure"])
        for words_, literal_ in found or []:
            filled = _command_word_variants(words_, literal_)
            if isinstance(filled, str):
                return filled
            out += filled
        # Counted over the whole command: each may hold a nested shell with readings of its own.
        _STATE["shifts"] += len(found or [])
        if found is None or len(out) > MAX_CHECKED_PATHS or _STATE["shifts"] > runner_words.MAX_IN_ALL:
            return denied_word("too_many")
    return out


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


def _put_args(
    body: str, name: str, args: list[str], *, split: bool = False, shifts: list[tuple[int, int]] | None = None
) -> str:
    """``body`` with its positional parameters replaced by ``args`` as text (``"$@"`` by every one of them).
    ``split``: the unquoted ones as bash leaves them, an argument that holds blanks several words, and one inside a
    longer double-quoted text bare in it, as an ``eval`` or a ``sh -c`` given that text reads it. ``shifts``: where
    each ``shift`` in it ends and how many arguments it drops (:func:`_shift_places`), for what comes after it."""
    from scout.kb import runner_words

    spans = _quoted_spans(body) if split else []
    every = args

    def spread(arg: str) -> str:
        """``arg`` unquoted: its expansions bare, so how their values split is judged as any other's, and each word of
        the rest quoted, so an operator in it stays text."""
        return "".join(
            piece.text if piece.live else re.sub(r"\S+", lambda m: shlex.quote(m[0]), piece.text)
            for piece in runner_words._pieces(arg)
        )

    def one(m: re.Match[str]) -> str:
        args = every
        for end, count in shifts or []:
            if end <= m.start() and count <= len(args):  # more than there are: it drops none
                args = args[count:]
        key = m[1] or m[2] or m[3] or m[4]
        if split and m[0][0] != '"' and key != "#":
            held = args if key in ("@", "*") else [name] if key == "0" else args[int(key) - 1 : int(key)]
            around = next((body[a] for a, b in spans if a <= m.start() < b), None)
            if held and around is None:
                return " ".join(spread(a) for a in held)
            if held and around == '"':
                return re.sub(r'(["\\])', r"\\\1", " ".join(held))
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


def _shift_places(masked: str, given: int) -> list[list[tuple[int, int]]]:
    """Where each ``shift`` in ``masked`` (a script or a function's body, its quotes masked) ends and how many
    arguments it drops, for :func:`_put_args`: once as written, and, where the text doesn't show one's number
    (``shift $n``), once for each of the ``given`` it may be."""
    found = [(m.end(), m[1] or "1") for m in _SHIFT_COUNT.finditer(masked)]
    if not found:
        return []
    unknown = range(1, given + 1) if not all(count.isdigit() for _, count in found) else range(1, 2)
    return [[(end, int(count) if count.isdigit() else n) for end, count in found] for n in unknown]


def _shifts_in_loop(body: str, masked: str) -> bool:
    """Whether a ``shift`` :func:`_shift_places` finds in ``masked`` may run more than once, so what it drops may
    already have been dropped before: a loop's word stands before it (quoted ones count) in ``body``."""
    ends = [m.end() for m in _SHIFT_COUNT.finditer(masked)]
    return bool(ends) and _LOOPS.search(body[: ends[-1]]) is not None


def _splits_args(body: str, args: list[str]) -> bool:
    """Whether ``body`` gives a runner or a command word an argument of its own that bash may split where zsh
    doesn't, so it is judged both ways (:func:`_put_args`)."""
    from scout.kb import runner_words

    return any(re.search(r"[\s$`]", a) for a in args) and runner_words.runs_its_arguments(body)


def _call_escape(name: str, args: list[str], depth: int, cwd: str = "") -> str | None:
    """A call of a function the command defines: each of its bodies with ``args`` put in, and, where the body may
    shift them (``shift``, ``set``, zsh's ``argv``), with the first few dropped too. A body runs in the caller's
    folder (``cwd``), on the caller's stdin."""
    stdin = _STATE["seg_stdin"]
    folders, stack = _seg_folders()
    results: list[str | None] = []
    # Every call and shift starts from the caller's variables as they are; what they leave is merged after.
    marks: dict[str, list[tuple[str, list[str]] | None]] = {}
    for body in _STATE["functions"][name]:
        own = _sets_args(body)  # `set -- a b; "$@"`: its arguments are its own, not the call's
        shifts = range(len(args) + 1) if _SHIFTS.search(body) and not own else range(1)
        for k in shifts:
            _STATE["calls"] += 1
            if _STATE["calls"] > MAX_CALLS:
                return denied_word("too_many")
            # Each call starts from the command's variables as they are, and what its body assigns stays its own.
            saved, defining = _enter_body(depth + 1), _STATE["defining"]
            # A body that sets its own arguments is walked strictly; one whose positional words _put_args can't
            # fill (`"$@[1]"`) as written, as a definition whose unresolved words are recorded.
            filled = own or _substitutable(body)
            _STATE["defining"] = (defining and not own) or (None if filled else "recorded")
            given = _STATE["args"]
            _STATE["args"] = [(args, bool(_SHIFTS.search(body)))]
            try:
                texts = [_put_args(body, name, args[k:])] if filled and not own else [body]
                if filled and not own:
                    splits = _splits_args(body, args[k:])
                    texts += [_put_args(body, name, args[k:], split=True)] if splits else []
                    # `cd $1; shift; cat $1`: each argument where it stands when the body reads it.
                    blank = _mask_quoted(body)
                    for at in _shift_places(blank, len(args)) if k == 0 or _shifts_in_loop(body, blank) else []:
                        texts += [_put_args(body, name, args[k:], split=s, shifts=at) for s in {False, splits}]
                for text in dict.fromkeys(texts):
                    found = _run_escape(
                        text, depth + 1, split=False, stdin=stdin, folders=folders, stack=stack, script=False
                    )
                    results.append(found)
            finally:
                _STATE["args"] = given
                _leave_body(saved, marks)
                _STATE["defining"] = defining
    _mark_caller(marks)
    return _merge(results)


def _words_escape(words: list[str], depth: int, gh_config: str | None = None) -> str | None:
    """``gh_config``: the ``GH_CONFIG_DIR`` the caller (an ``env`` in front) gives ``words``; their own assignments
    override it (see :func:`_gh_form`)."""
    form = _name_escape(words)
    while words and (_ASSIGN.match(words[0]) or words[0] in _KEYWORDS):
        if _sets_run_var(words[0]):
            return "env"
        if _GIT_CONFIG_VAR.match(words[0]):
            form = GIT_CONFIG_FORM
        if _XDG_CONFIG_VAR.match(words[0]):
            form = form or XDG_CONFIG_FORM
        if (own := _gh_config_dir(words[:1])) is not None:
            gh_config = own  # `GH_CONFIG_DIR=` (empty) too: gh is back in its own folder
        words = words[1:]
    found = _command_escape(words, depth, gh_config) if words else None
    return found if found == "env" else form or found


def _command_escape(words: list[str], depth: int, gh_config: str | None = None) -> str | None:
    command = words
    while command and _program(command[0]) in _PREFIX:
        command = command[1:]
    if command is not words and command and _ASSIGN.match(command[0]):
        return _words_escape(command, depth, gh_config)  # `sudo HOME=/a ls`: sudo sets the variables it is given
    found = _plain_escape(command, depth) if command else None
    if found is not None:
        return found
    git = _git_words(words)
    found = _git_escape(git) if git is not None else None
    if found is None and (gh := _gh_words(words)) is not None:  # both: `sudo gh alias set x git` names git too
        # Whatever stands between: `timeout 5 env -u GH_CONFIG_DIR gh`, `sudo gh` (sudo resets the environment)
        found = _gh_form(gh, _chain_gh_config(words[1 : len(words) - len(gh)], gh_config))
    if found is None and (security := _security_words(words)) is not None:
        found = _security_form(security)
    return found


def _shell_script(args: list[str], shell: str = "sh") -> str | None:
    """The program a shell is given with ``-c``, alone or in a cluster (``-c``, ``-fc``, ``-lc``, ``-ec``): the first
    word after its options (see :func:`_shell_programs`), each it may be on its own line; UNSEEN_INPUT when the
    gate can't read its options; else None."""
    found = _shell_programs(args, shell)
    if found is None:
        return UNSEEN_INPUT
    return "\n".join(args[at] for at in found) if found else None


def _bound_script(args: list[str], shell: str = "sh") -> list[str] | None:
    """A shell's ``-c`` program as it runs: the words after it are its ``$0``, ``$1``… (``sh -c 'cp x "$1"' _
    FILE`` writes FILE), put in where :func:`_put_args` can. Each text it may be is judged on its own
    (:func:`_bind_script`). UNSEEN_INPUT when the gate can't read its options (:func:`_shell_programs`): a program it
    can't find is one it can't see."""
    found = _shell_programs(args, shell)
    if found is None:
        return [UNSEEN_INPUT]
    if not found:
        return None
    return list(dict.fromkeys(text for at in found for text in _bind_script(_dq_unescape(args[at]), args[at + 1 :])))


# A script's `shift` (`shift`, `shift 2`): it moves its arguments, so each may become `$1`.
_SHIFT_WORD = re.compile(r"(?<![\w$-])shift(?![\w-])")
# The same, and the number it is given: digits, or what the text doesn't show (`$n`, `"$n"`).
_SHIFT_COUNT = re.compile(r"(?<![\w$-])shift(?![\w-])(?:[ \t]+(\d+(?![\w>])|[^\s;&|<>(){}#\d][^\s;&|<>]*))?")
# A loop, whose later passes start with the arguments its `shift`s left.
_LOOPS = re.compile(r"(?<![\w$-])(?:while|until|for|foreach|repeat)(?![\w-])")
# A positional parameter in any form, with the `\$`s before it an `eval` would expand (`\$$#` is `$2` there).
_ANY_POSITIONAL = re.compile(r"(?:\\\$)*\$(?:\{[0-9@*#][^}]*\}|[0-9@*#](?:\[[^\]]*\])?)")


def _bind_script(script: str, rest: list[str]) -> list[str]:
    """A shell script given ``rest`` as its ``$0``, ``$1``…: put in where :func:`_put_args` can. The texts are one
    script read several ways, so the caller judges each from the folder the shell starts in: joined, one's ``cd``
    would move the next. A ``shift`` drops arguments, so the script is read with each number of them gone from the
    start, with each ``shift`` applied where it stands (``cd $1; shift; cat $1`` reads its second argument in its
    first), and with the first kind one after another, for what a branch or a loop makes of them. Where the script sets
    its own (``set --``, ``argv=``), uses forms _put_args can't fill (``$@[1]``, ``${1:-x}``), or counts them in an
    ``eval`` (``eval "cp x \\$$#"``), its positional parameters are input the gate can't see. ``set -e``, ``set -o
    pipefail`` and the like set options, not arguments."""
    if not rest:
        return [script]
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
        texts = [_unseen_positionals(script)]
        if _splits_args(outside, rest):
            texts.append(_unseen_positionals(script, split=True))
        return texts
    name, args = rest[0], rest[1:]
    moves = _SHIFT_WORD.search(outside) or _SHIFT_WORD.search(_unquoted(outside))  # `sh""ift` is shift too

    def put(given: list[str], split: bool = False, at: list[tuple[int, int]] | None = None) -> str:
        pieces, last = [], 0
        for start, end in [*bodies, (len(script), len(script))]:
            here = [(e - last, n) for e, n in at or []]
            pieces += [_put_args(script[last:start], name, given, split=split, shifts=here), script[start:end]]
            last = end
        return "".join(pieces)

    splits = sorted({False, _splits_args(outside, rest)})
    if not moves:
        return list(dict.fromkeys(put(args, split) for split in splits))
    blank = masked
    for start, end in bodies:  # a function's own `shift` drops its call's arguments
        blank = blank[:start] + " " * (end - start) + blank[end:]
    every = range(len(args) + 1)
    starts_at = every if _shifts_in_loop(script, blank) else range(1)
    texts = [put(args[k:], split) for split in splits for k in every]
    for at in _shift_places(blank, len(args)):
        texts += [put(args[k:], split, at) for split in splits for k in starts_at]
    texts.append("\n".join(put(args[k:]) for k in every))
    return list(dict.fromkeys(texts))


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


def _unseen_positionals(script: str, split: bool = False) -> str:
    """``script`` with each positional parameter as input the gate can't see. One that can spread into several
    words (``"$@"``, ``${@: -2}``, ``$*``, zsh's ``$argv``) is two of them, each a word of its own even inside
    double quotes, so a ``cp`` given them still has a destination (``find a ~/.zshrc -exec bash -c 'cp
    "${@: -2}"' _ {} +``: review of #855, round 4). ``split``: so is any unquoted one, as bash splits it."""
    spans = _quoted_spans(script)

    def one(m: re.Match[str]) -> str:
        text = m[0].lstrip("\\")
        spread = text.startswith(("$@", "$*", "${@", "${*", "${#@", "${#*")) or _ARGV.fullmatch(text)
        quoted = any(a < m.start() < b and script[a] == '"' for a, b in spans)
        if not (spread or _ARRAY_ALL.fullmatch(text) or (split and not quoted)):
            return UNSEEN_INPUT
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


class _ShellArgs(NamedTuple):
    """How one shell reads its words (:func:`_shell_reading`)."""

    at: int  # where its operands start: the -c program, else the script file (len(args) when there are none)
    command: bool  # given -c, alone or in a cluster
    stdin: bool  # given -s
    unread: bool  # a word before its operands holds an expansion, or one its parser would refuse


# How each shell reads a cluster's `o` (and bash's `O`): zsh takes the rest of the word as the option's name
# (`-oextendedglob`), else the next word; bash and dash take the next word for each, and read the rest of the
# cluster as more options (`-xo pipefail`). `sh` may be either (macOS's /bin/sh runs what /private/var/select/sh
# names), and so may ksh: each is read both ways.
_SHELL_READINGS = {"zsh": ("zsh",), "bash": ("bash",), "dash": ("bash",)}
# The letters bash's and dash's own option parsers take in a cluster: `set`'s, the invocation's (c, i, l, r, s, D,
# O, o) and dash's (I, q, V). Any other letter is one they refuse, and the gate can't say what runs.
_SH_LETTERS = frozenset("abefhkmnptuvxBCEHPTcilrsDOoIqV")
# A word the shell rewrites before the shell it starts reads it: it may become any option (`-o$o`, `--${o}glob`,
# ``-o`echo x` ``), or more words than one (bash splits an unquoted `$o`).
_OPTION_EXPANDS = re.compile(r"[$`*?\[{]")
# A word that is one expansion and nothing else (`$f`, `"${f}"`, `$(…)`): after `-s`, it may be options.
_WHOLE_EXPANSION = re.compile(r"\$\w+|\$\{[^}]*\}|\$\(.*\)|`.*`", re.S)
# The name each expansion in a word reads, past zsh's flags and modifiers (`$f`, `${f:-x}`, `${^f}`, `${(Q)f}`).
_EXPANDED_NAME = re.compile(r"\$\{?(?:\([^)]*\))?[#!^=~+]*([A-Za-z_]\w*)")


# What makes a name an array: `f=(…)`, `f+=(…)`, an element set (`f[1]=-c`), `declare -a f`, `typeset -A f`, zsh's
# `set -A f`, `read -a f` (bash) and `read -A f` (zsh), `mapfile f`, `readarray f`.
_ARRAY_DECLARED = re.compile(
    r"(?<![\w$])([A-Za-z_]\w*)(?:\[[^\]\s]*\])?\+?=\(|(?<![\w$])([A-Za-z_]\w*)\[[^\]\s]*\]\+?="
    r"|\b(?:declare|typeset|local|readonly|export)\s+(?:-\w+\s+)*-\w*[aA]\w*\s+(?:-\w+\s+)*([A-Za-z_]\w*)"
    r"|\bset\s+[-+]A\s+([A-Za-z_]\w*)"
    r"|\bread\b[^;&|\n]*?\s-\w*[aA]\s*([A-Za-z_]\w*)"
    r"|\b(?:mapfile|readarray)\b(?:\s+-\S+(?:\s+(?!-)\S+)?)*\s+([A-Za-z_]\w*)"
)


def _assigned_arrays() -> set[str]:
    """The names of the arrays the commands walked so far make (:data:`_ARRAY_DECLARED`)."""
    return {name for m in _ARRAY_DECLARED.finditer("\n".join(_STATE["texts"])) for name in m.groups() if name}


def _operand_word(word: str) -> bool:
    """Whether a shell's word that holds an expansion is an operand however it expands: it starts with a literal
    that isn't ``-`` or ``+`` (``./$f``, ``scripts/$n.sh``: the words an array adds come after it), or with one
    scalar the command didn't make an array, followed by a ``/`` before any other expansion (``"$DIR/x.sh"``):
    every shell refuses a dash word holding ``/`` as options (``-c/x.sh``). A command substitution's output is
    never one: zsh splits it into words."""
    if word[:1] not in ("$", "`", "-", "+"):
        return True
    m = re.match(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))([^$`/]*/)", word)
    if m is None:
        return False
    name = m[1] or m[2]
    return not name.startswith("__scout_") and name not in _assigned_arrays()


# A device or /proc path, once its slashes and `.`/`..` steps are folded: never a script file (`/dev/stdin`).
_DEVICE_START = re.compile(r"/(?:dev|proc)(?:/|$)")
# A function definition (`f() {`, `function f`), `set`, or `source`/`.`: what may give `$1`… a value.
_SETS_POSITIONALS = re.compile(
    r"(?:^|[\s;&|(){}])(?:function\s+\S+|[^\s;&|(){}=]+\s*\(\s*\))"  # `f() {`, `"f"() {`, `function f`
    r"|(?:^|[\s;&|{])\(\s*\)\s*\{"  # zsh's anonymous function: `() { bash "$1"; } -s`
    r"|(?:^|[\s;&|(){}])source\s"  # `source x.sh -s`
    r"|(?:^|[;&|(){}\n]|\b(?:then|do|else|elif|if|while|until|time|exec|command|builtin|eval)\s)"
    r"\s*(?:[A-Za-z_]\w*=\S*\s+)*\.\s"  # `. x.sh -s`, in a command's place
    r"|(?:^|[\s;&|(){}])set(?:\s+(?:[-+][A-Za-z]*o\s+[^\s;&|()<>\0]+|[-+][A-Za-z]+))*+\s+(?:--?(?:\s|$)|[^-+\s;&|()<>\0])"
    # ^ `set -- -s`, `set a`; not `set -e`, `set -o pipefail`
    r"|(?:^|[\s;&|(){}/])[a-z]*sh\s+(?:[^;&|\n\0]*\s)?-[A-Za-z]*c(?:\s|$)"  # a `-c` program: `bash -c … _ -s`
)
# `for x; do`, `for x do`: a loop over the positionals, so its variable is one.
_POSITIONAL_LOOP = re.compile(r"\bfor\s+([A-Za-z_]\w*)\s*(?:;|\n|\s+do\b)")


def _positionals_settable() -> bool:
    """Whether the commands walked so far may set ``$1``…: a function (its calls' words), ``set``, or a sourced file
    given words."""
    return any(_SETS_POSITIONALS.search(_mask_quoted(text)) for text in _STATE["texts"])


def _positional_word(word: str) -> bool:
    """Whether ``word`` is one positional the commands may set (:func:`_positionals_settable`): ``$1``, ``${0}``,
    zsh's ``$argv``, or a ``for x;`` loop's variable."""
    m = re.fullmatch(r"\$\{?([0-9]+|argv|[A-Za-z_]\w*)\}?", word)
    if m is None:
        return False
    name = m[1]
    if name == "argv":
        return True
    if not name[0].isdigit():
        return any(name in _POSITIONAL_LOOP.findall(text) for text in _STATE["texts"])
    return _positionals_settable()


def _operand_value(value: str) -> bool:
    """Whether a value a shell's word may take is an operand (its script), not options, however the shell splits and
    globs it: its first word starts with a literal that isn't ``-``, ``+`` or a pattern, or holds a ``.`` or ``/``
    outside a bracket or brace (``*.sh``): every shell refuses an option word holding one (``-c.sh``, ``--x.sh``),
    and runs nothing. A value still holding an expansion counts only as :func:`_operand_word` does
    (``f="$HOME/bin/x.sh"``)."""
    known, guessed = _script_places(value)
    if any(_DEVICE_START.match(p) for p in (_fd_normal(value), known or "")) or any(map(_FD_DEVICE.fullmatch, guessed)):
        return False  # `/dev/stdin`, `/proc/self/fd/0`, `stdin` from /dev: not a script file
    if re.search(r"[$`]", value):
        return not re.search(r"\s", value) and _operand_word(value)
    if not value.split():
        return False
    first = value.split()[0]
    if re.match(r"[^-+*?\[{]", first):
        return True
    return re.search(r"[./]", re.sub(r"\[[^\]]*\]|\{[^}]*\}", "", first)) is not None


def _shell_reading(args: list[str], reading: str) -> _ShellArgs:
    """How a shell that reads its options as ``reading`` ("zsh" or "bash", see :data:`_SHELL_READINGS`) takes
    ``args``, its words: where its operands start, whether it was given ``-c`` or ``-s``, and whether any word
    before them is one the gate can't read (an expansion, or a cluster the shell would refuse). An expansion of a
    variable the command set (``o=extendedglob; zsh -o$o -c …``) is read with each value it may hold."""
    i, command, stdin, values = 0, False, False, 0

    def filled(at: int, *, whole: bool = False) -> _ShellArgs:
        # The reading with args[at] filled in, when each value the gate knows for it is one plain word (of no array
        # the command made) and every one reads the same; else unread.
        found = _substitute(args[at])
        plain = all(v and not _OPTION_EXPANDS.search(v) and not re.search(r"\s", v) for v in found)
        arrays = _assigned_arrays() & set(_EXPANDED_NAME.findall(args[at])) if "$" in args[at] else set()
        if not plain or arrays or len(found) > 8 or (whole and not all(found)):
            return _ShellArgs(at, command, stdin, True)
        readings = {_shell_reading([*args[:at], v, *args[at + 1 :]], reading) for v in found}
        return readings.pop() if len(readings) == 1 else _ShellArgs(at, command, stdin, True)

    while i < len(args):
        a = args[i]
        if values:  # `-o pipefail`, `-eo pipefail`, `-cO extglob`: the option's name
            if _OPTION_EXPANDS.search(a):
                return filled(i)
            values -= 1
            i += 1
            continue
        if a in ("--", "-"):
            i += 1  # the end of its options: `bash -c -- 'prog'`, `zsh -c - 'prog'`
            break
        if a.startswith(("-", "+")) and re.search(r"\s", a):
            return _ShellArgs(i, command, stdin, True)  # `zsh $(printf -- '-c\nprog')`: zsh splits the output
        if a.startswith(("-", "+")) and _OPTION_EXPANDS.search(a):
            return filled(i)  # `-o$o`, `--${o}glob`, ``-o`echo x` ``
        if a in ("--rcfile", "--init-file", "--emulate"):
            values = 1
            i += 1
            continue
        if a.startswith("--"):
            i += 1  # `--norc`, `--login`, `--emulate=sh`, zsh's `--extendedglob`
            continue
        if a.startswith(("-", "+")) and len(a) > 1:
            for k, ch in enumerate(a[1:], start=1):
                if ch == "c":
                    command = True
                elif ch == "s" and a[0] == "-":
                    stdin = True
                if reading == "zsh":
                    if ch == "o":
                        values = 0 if a[k + 1 :] else 1  # `-oextendedglob`: the rest of the word is the name
                        break
                elif ch not in _SH_LETTERS:
                    return _ShellArgs(i, command, stdin, True)  # `bash -Oextglob`: bash refuses `g`
                elif ch in "oO":
                    values += 1  # each takes the next word
            i += 1
            continue
        expands = not (command or stdin) and ("$" in a or "`" in a)
        if not (command or stdin) and any(map(_may_glob_device, [a, *(_substitute(a) if expands else [])])):
            return _ShellArgs(i, command, stdin, True)  # `bash /dev/std?n`: maybe stdin, maybe another file
        if any(_fd_placed(v) and not _stdin_named(v) for v in [a, *(_substitute(a) if expands else [])]):
            return _ShellArgs(i, command, stdin, True)  # `cd /dev/fd && bash 3 3<<< …`: a descriptor's text, unseen
        if expands and any(_DEVICE_START.match(_fd_normal(v)) and not _stdin_named(v) for v in _substitute(a)):
            # `d=/dev/fd/; bash "${d}3" 3<<< …`: a device other than its stdin (that one, `d=/dev; bash "$d/stdin"`,
            # is _stdin_args_at's), whose text the gate can't see
            return _ShellArgs(i, command, stdin, True)
        if expands and not _operand_word(a):
            # Its script, unless the word expands to options: one that may (`$f`, `"${f[@]}"`, `$(…)`, `${(z)x}`) is
            # read only with values the command gave it, of no array it made, each one its script however it splits
            # (_operand_value: `f=x.sh`, `for f in *.sh`); else read with them as words (`f=-c; bash $f …`).
            found = _substitute(a)
            arrays = _assigned_arrays() & set(_EXPANDED_NAME.findall(a))
            if 0 < len(found) <= 8 and not arrays and all(map(_operand_value, found)):
                break
            scalar = r"\$\{?(?:[A-Za-z_]\w*|[0-9])\}?"
            lone = i == len(args) - 1 and re.fullmatch(scalar, a) is not None and not _positional_word(a)
            if lone and not arrays and all(re.fullmatch(scalar, v) and not _positional_word(v) for v in found):
                # `bash "$f"`, `bash "$1"`: one scalar the command didn't set, and no word after it to be a program.
                # Whether it is quoted (`bash $f` may split) and what feeds its stdin are the eval-text check's
                # (_command_code_words), which sees the quotes. Not `$1` where the command may set it (a function's
                # call, `set --`): `f() { bash "$1"; }; f -s <<< …`.
                break
            return filled(i, whole=True)
        elif _WHOLE_EXPANSION.fullmatch(a) and i + 1 < len(args):
            return filled(i, whole=True)  # `bash -s $flags 'prog'`: `$flags` may be options
        break
    return _ShellArgs(i, command, stdin, False)


def _shell_readings(args: list[str], shell: str) -> list[_ShellArgs]:
    """:func:`_shell_reading` for each way ``shell`` may read its options."""
    return [_shell_reading(args, reading) for reading in _SHELL_READINGS.get(shell, ("bash", "zsh"))]


def _shell_programs(args: list[str], shell: str = "sh") -> list[int] | None:
    """Where in ``args`` the program a shell is given with ``-c`` is, once for each place it may be (``sh``'s
    readings may differ: see :data:`_SHELL_READINGS`), or none; None when the gate can't read the words before
    it (``zsh -o$o -c …``, ``bash -O$(…) -c …``): a program the gate can't find, not one that isn't there."""
    found: list[int] = []
    for reading in _shell_readings(args, shell):
        if reading.unread:
            return None
        if reading.command and reading.at < len(args) and reading.at not in found:
            found.append(reading.at)
    return found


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


# What eval or a nested shell may parse once the outer shell has expanded it (:func:`_eval_text_sink`). The words that
# run the word after them, before the command (`command eval`, `time -p eval`, `coproc eval`), each with the words it
# takes as its own (:data:`_PREFIX_VALUE`), and the keywords a simple command may start with.
_EVAL_PREFIXES = shell_prefixes.MODIFIERS | shell_prefixes.LAUNCHERS | {"env", "nohup", "coproc"}
_PREFIX_VALUE = re.compile(r"-.*|[A-Za-z_][A-Za-z0-9_]*=.*|[0-9.]+[smhd]?")
_HEAD_KEYWORDS = frozenset(("{", "}", "!", "do", "then", "else", "elif", "if", "while", "until"))
# The words that end a compound command: a pipe from one feeds a shell output the gate doesn't take apart.
_COMPOUND_ENDS = frozenset(("}", "done", "fi", "esac"))
# A value is safe to expand into code only when the gate knows it holds none: set in the command to literal text
# made of these characters (no shell operator, quote, glob, `$`, backtick, backslash or newline), plain references
# to other safe values, and numbers; or one of these variables, when the command never sets them.
_SAFE_PIECE = re.compile(r"[A-Za-z0-9_./@%+,:=^ -]*")
_TRUSTED_NAMES = frozenset(("HOME", "USER", "TMPDIR"))
# The setters :func:`_arith_facts` can't read a value from: zsh's `${(A)v::=…}` and the like.
_FLAGGED_ASSIGN = re.compile(r"\$\{\([^)]*\)[#^=~+]*([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?:{0,2}=")
# The builtins whose plain-name words only declare or unset a variable, never set it from elsewhere.
_NAME_ONLY_WORDS = frozenset(("export", "local", "declare", "typeset", "readonly", "integer", "float", "unset"))
_EVAL_WORD = re.compile(r"(?<![\w-])eval(?![\w-])")
# A head word that is a positional parameter (`"$@"`, `$1`, `${@[1]}`, `"$@[1]"`): a call's argument, which the
# command-word rule judges (a top-level one is denied there; a function body's is filled in from its calls).
_POSITIONAL_HEAD = re.compile(r'"?\$\{?[@*0-9]')
# What an arithmetic command `(( … ))` may hold (:func:`_arithmetic_at`): no quote, `;`, backtick or backslash.
_ARITHMETIC_TEXT = re.compile(r"[\w\s$+\-*/%<>=!&|^~?:,.\[\]#(){}]*")
# A shell's first operand that can only be a script's path, never an option (`scripts/$s.sh`, `"docs/$f"`, `~/x`):
# its first character is literal and no `-`. A script file is #840's.
_SCRIPT_PATH_OPERAND = re.compile(r'"?[A-Za-z0-9_./~]')
# A shell's first operand that is one quoted expansion (`"$f"`, `"${1}"`): one word, the script's path or an option
# such as `-c` or `-s`, so the words after it and its stdin may be code (:func:`_eval_text_sink`'s "operand").
_ONE_EXPANSION = re.compile(r'"\$(?:\{([A-Za-z_0-9]\w*)\}|([A-Za-z_]\w*)|([0-9]))"')
# A value a shell's `"$f"` operand may hold that can only be a script's path (:func:`_script_value`): its first
# character is literal and no `-` or `+`, or it starts with a plain `$HOME`, `$TMPDIR` (never set by the command) or
# another such variable, followed by `/` or nothing (`${HOME:+-c}`, `${g#./x}` and `${g:2}` may be `-c`); never a
# device or /proc path (`/dev/stdin`, `/dev/fd/0`), which reads code from stdin.
_SCRIPT_VALUE = re.compile(r"""["']?[A-Za-z0-9_./~]""")
_SCRIPT_VALUE_REF = re.compile(r"""["']?\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))(?=/|["']?$)""")
_DEVICE_PATH = re.compile(r"(?:^|/)(?:dev|proc)(?:/|$)")
# What find, xargs, parallel and fd put a file name or input line in place of in the words of the command they run.
_FIND_RUNNERS = frozenset(("-exec", "-execdir", "-ok", "-okdir"))
_FD_RUNNERS = frozenset(("-x", "--exec", "-X", "--exec-batch"))
# What may print the literal input :func:`_literal_input` trusts, unless the command redefines it; and what may
# write into a `>(…)` that reads code (:func:`_procsub_out_sinks`): programs that print only their words or their
# stdin. Anything else (a function, `eval`, `printenv`, `set`, `declare`) may print values the gate never sees.
_PRINTERS = frozenset(("echo", "printf"))
_PROCSUB_WRITERS = _PRINTERS | {"cat", "tee"}
_FD_PLACEHOLDERS = frozenset(("{}", "{.}", "{/}", "{//}", "{/.}"))
# GNU parallel's replacement strings: any `{…}` (`{}`, `{.}`, `{1}`, `{/}`, `{#}`, `{= perl =}`) in the program, and
# the options that name another one.
_PARALLEL_BRACES = "\0braces"
_PARALLEL_BRACE = re.compile(r"\{[^\s{}]*\}|\{=")
_PARALLEL_REPLACE = re.compile(
    r"-I.*|-i.*|--(?:replace|er|extensionreplace|bnr|basenamereplace|dnr|dirnamereplace|bner"
    r"|basenameextensionreplace|seqreplace|slotreplace)(?:=.*)?"
)
_ANY_TEXT = "\0any"
# A text :func:`_eval_text_sink` takes apart: one that may expand something into code, an expansion, a glob (zsh's
# `^`, `#`, `~` and `(a|b)` too), a process substitution, or a program find, xargs, parallel or fd puts text in,
# whose `{}` may be spelled with quotes (`{''}`, `{\}`).
_MAY_SINK = re.compile(r"[$`*?\[^#~(]|xargs|parallel|coproc", re.I)
_RUNNER_WORD = re.compile(r"(?<![\w-])(?:find|fd|fdfind|xargs|parallel)(?![\w-])")
# What turns on zsh's extended globs, where `^`, `#` and `~` glob (:func:`_sink_expansions`): Claude Code's shell
# runs with NO_EXTENDED_GLOB, and in bash they are literal. It is read with quotes, backslashes and underscores taken
# out, as zsh reads an option's name (`e_x_t_e_n_d_e_d_g_l_o_b`, any case): the option by name, `emulate`, any
# assignment to the `options` array (`options[…]=`, `options+=(…)`, `set -A options`, `typeset … options`), and
# `setopt` or any `-o`/`+o` given a value built at run time (`setopt $o`, `zsh -o ${o}glob`, `` set -o `…` ``), and
# `setopt -m` or a glob among setopt's words, which zsh matches against every option's name (`setopt -m 'e*dglob'`). A
# sourced file and ZDOTDIR (a planted `.zshenv`) turn it on too (:func:`_eval_text_sink`).
_EXTENDED_GLOB = re.compile(
    r"extendedglob|kshglob|emulate|zdotdir|(?<![\w-])(?:un)?setopt(?![\w-])[^;&|\n]*(?:[$`*?\[]|\s[-+]\w*m)"
    r"|(?<![\w$-])options\s*(?:\[|\+?=)|-A\s+options\b|(?:typeset|declare|local)[^;&|\n]*\boptions\b"
    r"|(?<![\w-])[-+]o\s*[^\s;&|]*[$`]",
    re.I,
)
# Programs a coprocess may be that run what is written to it as code (:func:`_coproc_runs_code`): a shell, an
# interpreter (:data:`_INTERPRETER`), and these.
_CODE_READERS = frozenset(
    ("osascript", "awk", "gawk", "mawk", "nawk", "lua", "tclsh", "expect", "Rscript", "ed", "ex", "vi", "vim", "nvim")
    + ("gdb", "mysql", "psql", "sqlite3", "script", "ssh", "dc")
)
# A process substitution kept as one word by :func:`_simple_commands`: this mark, then its command.
_PROCSUB = "\0procsub:"


@dataclass
class _Simple:
    """A simple command (:func:`_simple_commands`): its words as written, without its redirections; its here-strings
    and here-documents (by number); the command of each `< <(…)` that feeds its stdin, and of each `>(…)` it writes
    to (`> >(sh)`, `tee >(sh)`); what feeds it through a pipe: the command before it, or None, and whether that one
    ends a compound command (`{ …; } | sh`); and whether a `(` is glued to its last word (`docs/(a|b).md`, `@(a|b)`:
    a zsh glob or bash extglob the tokenizer splits off). ``start`` and ``end`` place it in the text, redirections
    included, and ``out_spans`` each `>(…)` of ``out_subs`` (with its `>`, `2>` or `>>` when it is a redirection's
    target)."""

    words: list[str] = field(default_factory=list)
    herestrings: list[str] = field(default_factory=list)
    heredocs: list[int] = field(default_factory=list)
    stdin_subs: list[str] = field(default_factory=list)
    out_subs: list[str] = field(default_factory=list)
    out_spans: list[tuple[int, int]] = field(default_factory=list)
    start: int = -1
    end: int = -1
    feeder: _Simple | None = None
    fed_by_compound: bool = False
    glued_paren: bool = False


def _plain_word(raw: str) -> str | None:
    """The shell word ``raw`` (as written) with its quotes taken off, or None when it expands anything."""
    if raw.startswith(_PROCSUB):
        return None
    parts = _value_parts(_unshield(raw))
    return parts[0] if parts is not None and len(parts) == 1 else None


def _simple_commands(shell: str) -> list[_Simple]:
    """The simple commands of the shell text ``shell`` (here-documents cut out: :func:`_split_heredocs`), as
    :class:`_Simple`. `;`, `&`, `&&`, `||`, a newline, `(` and `)` split them, and a pipe too, which makes the
    command before it the feeder of the next. A redirection is taken out with its target (`2>/dev/null`, `>&2`,
    `&>f`, `>|f`); a here-string's word, a here-document's number and a `< <(…)`'s command are kept. A process
    substitution (`<(…)`, `>(…)`) is one word: :data:`_PROCSUB` and its command."""
    words = _shell_words(shell)
    commands = [_Simple()]
    last_word = ""

    def glued(a: int, b: int) -> bool:
        return b < len(words) and words[b][0] == words[a][0] + len(words[a][1])

    def touch(current: _Simple, a: int, b: int) -> None:
        current.start = a if current.start < 0 else current.start
        current.end = max(current.end, b)

    def procsub_end(k: int) -> tuple[str, int] | None:
        """At a `<(`, `>(` or zsh's `=(` starting at word k: its command and the index of the word after it."""
        if (
            words[k][1] in ("<", ">", "=")
            and glued(k, k + 1)
            and words[k + 1][1] == "("
            and (words[k][1] != "=" or k == 0 or not glued(k - 1, k))
        ):
            start = words[k + 1][0]
            end = _closing(shell, start)
            j = k + 2
            while j < len(words) and words[j][0] < end:
                j += 1
            return shell[start + 1 : end - 1], j
        return None

    k = 0
    while k < len(words):
        at, word = words[k]
        current = commands[-1]
        at_head = all(_plain_word(w) in _HEAD_KEYWORDS for w in current.words)
        if at_head and word == "[[":  # a test: its `<`, `>` and `||` are its own
            k += 1
            while k < len(words) and words[k][1] != "]]":
                k += 1
            k += 1
            continue
        if at_head and word == "(" and glued(k, k + 1) and words[k + 1][1] == "(" and _arithmetic_at(shell, at):
            end = _closing(shell, at)  # `(( … ))`: arithmetic, #1017's
            while k < len(words) and words[k][0] < end:
                k += 1
            continue
        sub = procsub_end(k)
        if sub is not None:
            close = _closing(shell, words[k + 1][0])
            touch(current, at, close)
            current.words.append(_PROCSUB + sub[0])
            if word == ">":
                current.out_subs.append(sub[0])  # `tee >(sh)`
                current.out_spans.append((at, close))
            k = sub[1]
            continue
        if word in ("<", ">") or (word == "&" and glued(k, k + 1) and words[k + 1][1] in ("<", ">")):
            op_at = at
            if current.words and current.words[-1].isdigit() and k and glued(k - 1, k):
                current.words.pop()  # `2>`
                op_at = words[k - 1][0]
            op = word
            k += 1
            while k < len(words) and words[k][1] in ("<", ">", "&", "|") and glued(k - 1, k):
                op += words[k][1]  # `>>`, `>&`, `>|`, `<<<`, `<<`
                k += 1
            if k < len(words) and procsub_end(k) is not None:
                inner, after = procsub_end(k)  # type: ignore[misc]
                close = _closing(shell, words[k + 1][0])
                touch(current, op_at, close)
                if op in ("<", "<>"):
                    current.stdin_subs.append(inner)  # `< <(…)`, `<> <(…)`
                elif ">" in op:
                    current.out_subs.append(inner)  # `> >(sh)`, `3> >(sh)`
                    current.out_spans.append((op_at, close))
                k = after
            elif k < len(words) and words[k][1] not in (";", "&", "|", "(", ")", "\n", "<", ">"):
                touch(current, op_at, words[k][0] + len(words[k][1]))
                target = words[k][1]
                if op == "<<<":
                    current.herestrings.append(target)
                elif op.startswith("<<") and (m := _HD_MARK.fullmatch(target)):
                    current.heredocs.append(int(m[1]))
                k += 1
            continue
        if word == "|" and not (k + 1 < len(words) and words[k + 1][1] == "|" and glued(k, k + 1)):
            feeder = current if current.words else None
            commands.append(_Simple(feeder=feeder, fed_by_compound=last_word in _COMPOUND_ENDS or last_word == ")"))
            if k + 1 < len(words) and words[k + 1][1] == "&" and glued(k, k + 1):
                k += 1  # `|&`
            last_word = word
            k += 1
            continue
        if word == "(" and current.words and k and glued(k - 1, k):
            before = words[k - 1][1]
            if not (k + 1 < len(words) and words[k + 1][1] == ")") and before not in ("(", "$", "<", ">", "\\"):
                current.glued_paren = current.glued_paren or not before.endswith("=")  # not `a=(…)` or `f()`
        if word in (";", "&", "|", "(", ")", "\n"):
            if word == "|":
                k += 1  # `||`
            commands.append(_Simple())
            last_word = word
            k += 1
            continue
        touch(current, at, at + len(word))
        current.words.append(word)
        last_word = _plain_word(word) or word
        k += 1
    return [c for c in commands if c.words or c.herestrings or c.heredocs or c.stdin_subs]


def _without_substitutions(text: str) -> str:
    """``text`` with each command substitution (``$(…)``, a backtick) in it put as ``0``: arithmetic's operand, whose
    command is a text the walk reads on its own."""
    out, i = [], 0
    while i < len(text):
        if text.startswith("$(", i) and not text.startswith("$((", i):
            i = _closing(text, i + 1)
            out.append("0")
        elif text[i] == "`":
            end = text.find("`", i + 1)
            i = len(text) if end < 0 else end + 1
            out.append("0")
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _arithmetic_bodies(text: str) -> set[str]:
    """What the walk reads as a subshell's text in each arithmetic expansion ``$(( … ))`` of ``text`` that is
    arithmetic (:func:`_arithmetic_at`): ``( … )``, which the shell never runs as commands."""
    out: set[str] = set()
    for m in re.finditer(r"\$\(\(", text):
        if _arithmetic_at(text, m.start() + 1):
            out.add(text[m.start() + 2 : _closing(text, m.start() + 1) - 1])
    return out


def _arithmetic_at(shell: str, at: int) -> bool:
    """Whether the `((` at ``at`` in ``shell`` is an arithmetic command: it closes with a glued `))` and holds only
    what arithmetic can (:data:`_ARITHMETIC_TEXT`), with no two words side by side. Otherwise bash and zsh read it as
    nested subshells (`((eval "echo $v") )`), whose commands count."""
    end = _closing(shell, at)
    inner = _without_substitutions(shell[at + 2 : end - 2])
    return (
        shell[end - 2 : end] == "))"
        and _ARITHMETIC_TEXT.fullmatch(inner) is not None
        and not re.search(r"[\w\]}]\s+[\w$]", inner)
    )


def _stdin_sinks(command: _Simple, bodies: list[tuple[str, bool]]) -> list[tuple[str, str]]:
    """What a command that runs its stdin as code gets there (:func:`_code_words`): its here-strings, its expanding
    here-documents, a `< <(…)`'s words, and all a pipe feeds it: every word but the first, here-string, expanding
    here-document and `< <(…)` of each command before it in the pipeline (`echo "$v" | tee f | sh`), or "deny" when
    one of them ends a compound command, whose output the gate doesn't take apart."""
    out = [(w, "word") for w in command.herestrings]
    out += [(bodies[n][0], "body") for n in command.heredocs if n < len(bodies) and bodies[n][1]]
    for inner in command.stdin_subs:
        out += _procsub_sinks(inner)
    current: _Simple | None = command
    while current is not None:
        if current.fed_by_compound:
            return [*out, ("", "deny")]
        feeder = current.feeder
        if feeder is not None:
            out += [(w, "word") for w in feeder.words[1:]] + [(w, "word") for w in feeder.herestrings]
            out += [(bodies[n][0], "body") for n in feeder.heredocs if n < len(bodies) and bodies[n][1]]
            for inner in feeder.stdin_subs:
                out += _procsub_sinks(inner)
        current = feeder
    return out


def _procsub_sinks(inner: str) -> list[tuple[str, str]]:
    """What a process substitution prints, as far as the gate reads it: every word of its commands but the first,
    its here-strings and its expanding here-documents."""
    shell, bodies = _split_heredocs(inner)
    out: list[tuple[str, str]] = []
    for command in _simple_commands(shell):
        out += [(w, "word") for w in command.words[1:]] + [(w, "word") for w in command.herestrings]
        out += [(bodies[n][0], "body") for n in command.heredocs if n < len(bodies) and bodies[n][1]]
    return out


def _env_split_strings(args: list[str]) -> list[tuple[str, str]]:
    """The strings ``env -S`` (``--split-string``, ``-vS…``) splits into a command among ``env``'s words ``args``,
    each an "env" sink: env puts ``${NAME}`` in itself. A word there the gate can't read may be one too."""
    out: list[tuple[str, str]] = []
    k = 0
    while k < len(args):
        plain = _plain_word(args[k])
        if plain is None:
            if not _ASSIGN_WORD.match(args[k]):
                out.append((args[k], "env"))
        elif plain in ("-S", "--split-string"):
            if k + 1 < len(args):
                out.append((args[k + 1], "env"))
            k += 1
        elif plain.startswith("--split-string="):
            out.append((args[k], "env"))
        elif m := re.fullmatch(r"-[A-Za-z]*S(.*)", plain, re.S):
            out.append((args[k] if m[1] else (args[k + 1] if k + 1 < len(args) else ""), "env"))
            k += 0 if m[1] else 1
        elif not (plain.startswith("-") or _ASSIGN_WORD.match(args[k])):
            break
        k += 1
    return out


def _code_words(
    command: _Simple, bodies: list[tuple[str, bool]], printers: frozenset[str] = frozenset()
) -> list[tuple[str, str]]:
    """The text in the simple command ``command`` that a shell parses as code once it has expanded it
    (:func:`_command_code_words`), and what it writes into a ``>(…)`` that runs code (:func:`_procsub_out_sinks`),
    which a lone ``}`` or ``exec`` does too."""
    return _command_code_words(command, bodies, printers & _PRINTERS) + _procsub_out_sinks(command, bodies, printers)


def _command_code_words(
    command: _Simple, bodies: list[tuple[str, bool]], printers: frozenset[str] = frozenset()
) -> list[tuple[str, str]]:
    """The text in the simple command ``command`` that a shell parses as code once it has expanded it, each with how
    it expands: "word" (a shell word as written), "body" (an expanding here-document), "env" (``env -S``'s string)
    or "deny" (text the gate can't take apart). That is ``eval``'s words, behind any prefix; a shell's ``-c``
    program, wherever the shell stands (``find … -exec sh -c``, ``xargs sh -c``), and a ``-c`` program of a program
    run by its path (``./mysh -c``: a link to a shell); ``trap``'s command; ``emulate -c``'s code; what a shell,
    ``source`` or ``.`` runs from its stdin or a process substitution (:func:`_stdin_sinks`); ``env -S``'s string.
    A head word the gate can't read (``$c "echo $v"``, ``$'eval'``) may be any of these: all its words count, and
    its stdin too; so do all a shell's words when an option or its script is such a word (``bash $'-c' …``). A
    shell's ``"$f"`` operand is an "operand" ("operand-fed" when words follow it or something feeds its stdin): ``f``
    may be ``-c`` or ``-s``. ``printers`` are the ``echo`` and ``printf`` the command leaves as they are
    (:func:`_literal_input`)."""
    words = command.words
    out: list[tuple[str, str]] = []
    i, after_prefix = 0, False
    while i < len(words):
        raw, plain = words[i], _plain_word(words[i])
        if _ASSIGN_WORD.match(raw) or plain in _HEAD_KEYWORDS:
            i += 1
        elif plain == "function":
            i += 2  # `function f { …`: its name
        elif plain is not None and _program(plain) in _EVAL_PREFIXES:
            if _program(plain) == "env":
                out += _env_split_strings(words[i + 1 :])
            after_prefix = True
            i += 1
            while i < len(words) and (
                _ASSIGN_WORD.match(words[i]) or _PREFIX_VALUE.fullmatch(_plain_word(words[i]) or "")
            ):
                i += 1
        else:
            break
    if i >= len(words):
        return out + (_stdin_sinks(command, bodies) if command.herestrings or command.heredocs else [])
    head = _plain_word(words[i])
    if head is None and _POSITIONAL_HEAD.match(words[i]):
        return out  # `"$@"`, `$1` as a function body's command word: the command-word rule's (WRAPPER_WORD)
    if head is None:
        return out + [(w, "word") for w in words[i + 1 :]] + _stdin_sinks(command, bodies)
    name, args = _program(head), words[i + 1 :]
    if name == "eval":
        out += [(w, "word") for w in args]
    elif name == "trap":
        rest = args[1:] if args[:1] == ["--"] else args
        if rest and rest[0] not in ("-", "-l", "-p"):
            out.append((rest[0], "word"))
    elif name == "emulate":
        at = next((k for k, a in enumerate(args) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)
        if at is not None:
            out += [(w, "word") for w in args[at + 1 :]]
    elif name in ("source", "."):
        operand = args[0] if args else ""
        if operand.startswith(_PROCSUB):
            out += _procsub_sinks(operand[len(_PROCSUB) :])
        if operand.startswith(_PROCSUB) or _stdin_named(_plain_word(operand) or "") or _positional_word(operand):
            out += _stdin_sinks(command, bodies)
    elif after_prefix and "eval" in (plains := [_plain_word(w) for w in args]):
        out += [(w, "word") for w in args[plains.index("eval") + 1 :]]  # `sudo -u x eval`, `coproc NAME { eval`
    for k in range(i, len(words)):
        plain = _plain_word(words[k])
        if plain is not None and (m := re.fullmatch(r"--exec(?:-batch)?=(.+)", plain, re.S)):
            plain = m[1]  # fd's `--exec=sh -c …`
        if plain is None or not (_program(plain) in _SHELLS or (k == i and "/" in plain)):
            continue
        rest = words[k + 1 :]
        plains = [_plain_word(a) for a in rest]
        shell = _program(plain) if _program(plain) in _SHELLS else "sh"
        ats = _shell_programs([p if p is not None else "\0" for p in plains], shell)
        # Its -c program's word; any word, when the gate can't read the options before it (`sh $OPTS -c "$x"`).
        for at in range(len(rest)) if ats is None else ats:
            out.append((rest[at], "word"))
            replaced = _replace_strings(words[: k + 1])
            program = _plain_word(rest[at])  # `'echo {''}'` and `echo\ {\}` hold `{}` too; `"echo {$e}"` may
            if (
                replaced
                and (
                    program is None
                    or any(
                        r == _ANY_TEXT or r in program or (r == _PARALLEL_BRACES and _PARALLEL_BRACE.search(program))
                        for r in replaced
                    )
                )
                and not _literal_input(command, words[:k], printers)
            ):
                out.append(("", "deny"))  # `find … -exec sh -c 'echo {}' \;`: a file name put into the program
        if ats is None and _program(plain) in _SHELLS and k == i:
            out += _stdin_sinks(command, bodies)  # and its stdin: the options may be `-s`
        if ats is None or ats:
            continue
        if _program(plain) not in _SHELLS or k != i:
            continue  # a program by its path reads its stdin as it likes; a shell named later is an argument
        first = next((j for j, p in enumerate(plains) if p is None or not p.startswith(("-", "+"))), None)
        if first is not None and rest[first].startswith(_PROCSUB):
            out += _procsub_sinks(rest[first][len(_PROCSUB) :]) + _stdin_sinks(command, bodies)
        elif any(p is None for p in plains[: first or 0]):
            out += [(w, "word") for w in rest] + _stdin_sinks(command, bodies)  # `bash $'-c' …`
        elif first is not None and plains[first] is None:
            operand = rest[first]
            if _ONE_EXPANSION.fullmatch(operand):  # `bash "$f" …`: a script, or `-c`/`-s` and code after it
                stdin = _stdin_sinks(command, bodies)  # judged even for a script: `f=./x.sh` may link to /dev/stdin
                fed = bool(rest[first + 1 :] or stdin or command.feeder is not None)
                out += [(operand, "operand-fed" if fed else "operand"), *stdin]
            elif not _SCRIPT_PATH_OPERAND.match(operand):  # `bash $f`: may split into `-c` and a program
                out += [(w, "word") for w in rest] + _stdin_sinks(command, bodies)
        elif _stdin_args_at([p or "" for p in plains], shell) is not None:
            out += _stdin_sinks(command, bodies)
    return out


def _procsub_out_sinks(
    command: _Simple, bodies: list[tuple[str, bool]], writers: frozenset[str]
) -> list[tuple[str, str]]:
    """What the simple command ``command`` writes into a ``>(…)`` that runs code from its stdin
    (:func:`_reads_code`): ``echo "$v" > >(sh)`` and ``echo "$v" | tee >(sh)`` feed that shell as a pipe would, so
    every word but the first and all that feeds the command count (:func:`_stdin_sinks`). Only a writer the gate
    reads (``writers``: echo, printf, cat or tee the command leaves as they are) may write there, and only after one
    such; any other (a function, ``eval``, ``printenv``, ``set``, a compound command, an ``exec`` that leaves it
    open, a word the gate can't read) is "deny"."""
    if not any(_reads_code(inner) for inner in command.out_subs):
        return []
    current: _Simple | None = command
    while current is not None:
        if current.fed_by_compound:
            return [("", "deny")]
        head = next((_plain_word(w) for w in current.words if not _ASSIGN_WORD.match(w)), "")
        if head is None or head not in writers:
            return [("", "deny")]  # `g > >(sh)`, `eval '…' > >(sh)`, `printenv v | tee >(sh)`
        current = current.feeder
    words = [w for w in command.words[1:] if not w.startswith(_PROCSUB)]
    subs = [sink for w in command.words[1:] if w.startswith(_PROCSUB) for sink in _procsub_sinks(w[len(_PROCSUB) :])]
    return [(w, "word") for w in words] + subs + _stdin_sinks(command, bodies)


def _procsub_pipes(text: str) -> list[str | None]:
    """The command text ``text`` with each writer into a ``>(…)`` that runs code (:func:`_reads_code`) piped into
    that reader instead, as the shell feeds it: ``W > >(R)`` (``2>``, ``>>``) as ``W | R``, and ``W | tee >(R)`` as
    ``W | R`` (tee copies its stdin there), so the walk judges what ``W`` prints, literal text included, as it judges
    any shell's piped input (:func:`run_escape`). ``R`` goes in braces, so a reader of several commands
    (``>(true; sh)``) stays one, as it is in the ``>(…)``; a newline ends it, so a trailing ``&`` or comment parses.
    None for one it can't rewrite: text with a here-document, a compound command feeding the writer, or a ``tee``
    the command doesn't pipe into."""
    shell, bodies = _split_heredocs(text)
    out: list[str | None] = []
    for command in _simple_commands(shell):
        readers = [(inner, span) for inner, span in zip(command.out_subs, command.out_spans, strict=True)]
        readers = [(inner, span) for inner, span in readers if _reads_code(inner)]
        if not readers:
            continue
        chain: list[_Simple] = []
        current: _Simple | None = command
        while current is not None:
            chain.insert(0, current)
            if current.fed_by_compound:
                break
            current = current.feeder
        head = next((_plain_word(w) for w in command.words if not _ASSIGN_WORD.match(w)), None)
        if bodies or chain[0].fed_by_compound or any(c.start < 0 for c in chain):
            out += [None] * len(readers)
            continue
        if head == "tee":  # `W | tee >(R)`: W's output, which tee copies
            chain = chain[:-1]
            if not chain:
                out += [None] * len(readers)
                continue
            start, end, cuts = chain[0].start, chain[-1].end, []
        else:
            start, end, cuts = chain[0].start, command.end, sorted(span for _inner, span in readers)
        piece, at = "", start
        for a, b in cuts:
            piece += shell[at:a]
            at = b
        piece += shell[at:end]
        out += [f"{piece} | {{ {inner}\n}}" for inner, _span in readers]  # braced: `>(true; sh)` stays one reader
    return out


def _run_words(words: list[str]) -> list[str | None]:
    """What may be the program the simple command ``words`` runs (as plain words: None for one the gate can't
    read), behind assignments, ``{`` and prefixes (:data:`_EVAL_PREFIXES`): the first other word; or, when a prefix
    takes an option, every word after them, since the option's value can't be told from the program (``env -u HOME
    sh``, ``timeout -s KILL 9 sh``)."""
    plains = [_plain_word(w) for w in words]
    k, optioned = 0, False
    while (
        k < len(plains)
        and plains[k] is not None
        and (_ASSIGN_WORD.match(words[k]) or _program(plains[k] or "") in _EVAL_PREFIXES or plains[k] == "{")
    ):
        k += 1
        while k < len(plains) and plains[k] is not None and _PREFIX_VALUE.fullmatch(plains[k] or ""):
            optioned = optioned or (plains[k] or "").startswith("-")
            k += 1
    return plains[k:] if optioned else plains[k : k + 1]


def _runs_code(plain: str | None) -> bool:
    """Whether the plain word ``plain`` (None: one the gate can't read) names a program that runs what it reads as
    code: a shell, an interpreter or another code reader (:data:`_CODE_READERS`)."""
    if plain is None:
        return True
    name = _program(plain)
    return name in _SHELLS or name in _CODE_READERS or bool(_INTERPRETER.match(name))


def _reads_code(inner: str) -> bool:
    """Whether the command text ``inner`` (a process substitution's) runs what it reads on its stdin as code: a
    shell with no ``-c`` program and no script (:func:`_stdin_args_at`), ``source``/``.`` of stdin, an interpreter
    or another code reader (:data:`_CODE_READERS`), a command word the gate can't read, or another ``>(…)`` that
    does."""
    for command in _simple_commands(_split_heredocs(inner)[0]):
        if any(_reads_code(sub) for sub in command.out_subs):
            return True
        run = _run_words(command.words)
        if len(run) > 1:
            if any(_runs_code(word) for word in run):
                return True  # `env -u HOME sh`: any word after an option may be the program
            continue
        if not run:
            continue
        head = run[0]
        if head is None:
            return True
        plains = [_plain_word(w) for w in command.words]
        k = len(plains) - len(run)
        name, args = _program(head), [p if p is not None else "\0" for p in plains[k + 1 :]]
        if name in _SHELLS:
            shell = name
            programs = _shell_programs(args, shell)  # None: options it can't read, so maybe stdin's code
            if programs is None or (not programs and _stdin_args_at(args, shell) is not None):
                return True
        elif name in ("source", ".") and (not args or _stdin_named(args[0]) or _positional_word(args[0])):
            return True
        elif name in _CODE_READERS or _INTERPRETER.match(name):
            return True
    return False


def _literal_input(command: _Simple, words: list[str], printers: frozenset[str]) -> bool:
    """Whether what xargs (among ``words``, the words before a shell in ``command``) puts in place of its replacement
    string is known: no find, parallel or fd there, and the pipe into the command starts with an ``echo`` or
    ``printf`` the command leaves as it is (``printers``: no function or alias of that name) of plain literal words
    (:data:`_SAFE_PIECE`), nothing else feeding it (``echo docs/a.md | xargs -I{} sh -c '… {}'``)."""
    plains = [_plain_word(w) for w in words]
    if any(p in _FIND_RUNNERS or (p is not None and _program(p) in ({"parallel"} | _FD_NAMES)) for p in plains):
        return False
    feeder = command.feeder
    if feeder is None or command.fed_by_compound or feeder.feeder is not None or feeder.fed_by_compound:
        return False
    if feeder.herestrings or feeder.heredocs or feeder.stdin_subs or command.herestrings or command.stdin_subs:
        return False
    fed = [_plain_word(w) for w in feeder.words]
    return bool(fed) and fed[0] in printers and all(w is not None and _SAFE_PIECE.fullmatch(w) for w in fed[1:])


def _replace_strings(words: list[str]) -> set[str]:
    """What the words before a shell (``words``, as written) put a file name or an input line in place of in its
    program: ``{}`` behind find's ``-exec``/``-execdir``/``-ok``/``-okdir`` and GNU parallel, fd's placeholders behind
    its ``-x``/``-X`` (``{}``, ``{.}``, ``{/}``, ``{//}``, ``{/.}``), and xargs' ``-I``/``-J`` string (``{}`` for
    ``-i``/``--replace``; :data:`_ANY_TEXT` for one the gate can't read)."""
    out: set[str] = set()
    plains = [_plain_word(w) for w in words]
    for k, plain in enumerate(plains):
        if plain in _FIND_RUNNERS:
            out.add("{}")
        if plain is not None and _program(plain) == "parallel":
            out.add(_PARALLEL_BRACES)
            if any(p is None or _PARALLEL_REPLACE.fullmatch(p) for p in plains[k + 1 :]):
                out.add(_ANY_TEXT)  # `parallel -I ,, sh -c 'echo ,,'`, `--er`, `--seqreplace`
        if plain is not None and _program(plain) in _FD_NAMES:
            if any(
                p is None or p in _FD_RUNNERS or p.startswith("--exec") or re.fullmatch(r"-[A-Za-z]*[xX]\w*", p)
                for p in plains[k + 1 :]
            ):
                out |= _FD_PLACEHOLDERS  # `fd -x sh -c 'echo {/}'`; `-Hx` too
        if plain is None or _program(plain) != "xargs":
            continue
        for j in range(k + 1, len(plains)):
            option = plains[j]
            if option is None or not option.startswith("-"):
                break
            if option in ("-I", "-J"):
                given = plains[j + 1] if j + 1 < len(plains) else "{}"
                out.add(given if given is not None else _ANY_TEXT)  # `-I "$r"`: any text may be it
            elif option.startswith(("-I", "-J")):
                out.add(option[2:])
            elif option in ("-i", "--replace"):
                out.add("{}")
            elif option.startswith(("-i", "--replace=")):
                out.add(option.split("=", 1)[1] if option.startswith("--") else option[2:])
    return {r for r in out if r}


def _sink_expansions(
    text: str, *, body: bool = False, glob: bool = False, extended: bool = False
) -> tuple[set[str], bool]:
    """The variables the text ``text`` expands where the shell then parses the result as code (:func:`_code_words`),
    and whether it expands anything the gate can't call safe there: a positional or special parameter (``$1``,
    ``$@``, ``$*``, ``$0``, ``$-``), a ``${…}`` with anything but a name (an operator, a flag, a subscript,
    indirection: ``${v:-x}``, ``${(P)v}``, ``${v@E}``), ``$'…'`` with an escape, a command's output but for a
    number; or an expansion that joins with the text beside it into one (a ``$``, backtick or backslash before it,
    a ``(`` or backtick after it: ``eval "echo \\$$a …"``). ``text`` is a shell word as written, or (``body``) an
    expanding here-document's body, where quotes are plain text. With ``glob`` (a shell word the outer shell
    expands), an unquoted ``*``, ``?`` or ``[…]`` is unsafe too, and with ``extended`` (the command turns on zsh's
    extended globs: :data:`_EXTENDED_GLOB`) a ``^``, ``#`` or ``~`` but for a tilde: they put in file names, which
    the shell then parses (``eval echo docs/*`` once a run made ``docs/x$(…)``).
    Single-quoted and escaped text expands nothing; ``$?``, ``$#``, ``${#v}`` and arithmetic are numbers."""
    names: set[str] = set()
    unsafe = False
    seq: list[str | None] = []  # the text as the shell hands it on: characters, and None for an expansion
    i, n, quoted = 0, len(text), body
    while i < n:
        c, nxt = text[i], text[i + 1 : i + 2]
        if c == "\\":
            if quoted and nxt not in ("$", "`", "\\", "\n", "" if body else '"'):
                seq.append(c)
                i += 1
            else:
                seq += [nxt] if nxt != "\n" else []
                i += 2
        elif c == "'" and not quoted:
            end = text.find("'", i + 1)
            end = n if end < 0 else end
            seq += list(text[i + 1 : end])
            i = end + 1
        elif c == '"' and not body:
            quoted = not quoted
            i += 1
        elif c == "`":
            end = text.find("`", i + 1)
            end = n if end < 0 else end
            unsafe = unsafe or not _number_body(text[i + 1 : end])
            seq.append(None)
            i = end + 1
        elif (
            glob
            and not quoted
            and (
                c in "*?"
                or (c == "[" and "]" in text[i + 1 :])
                or (extended and (c in "^#" or (c == "~" and i and text[i - 1] not in "=:")))
            )
        ):
            unsafe = True  # `eval echo docs/*`, zsh's `docs/^a.md`: a file name the outer shell puts in, parsed again
            seq.append(c)
            i += 1
        elif c != "$":
            seq.append(c)
            i += 1
        elif nxt == "'" and not quoted:  # `$'…'`: its escapes can spell anything
            j = i + 2
            while j < n and text[j] != "'":
                unsafe = unsafe or text[j] == "\\"
                seq.append(text[j])
                j += 2 if text[j] == "\\" else 1
            i = j + 1
        elif nxt in ("(", "["):
            end = _closing(text, i + 1)
            if nxt == "(" and text[i + 2 : i + 3] != "(" and not _number_body(text[i + 2 : end - 1]):
                unsafe = True
            seq.append(None)
            i = end
        elif nxt == "{":
            end = _closing(text, i + 1)
            m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)|#[A-Za-z_][A-Za-z0-9_]*|[?#$!]|#", text[i + 2 : end - 1])
            if m is None:
                unsafe = True
            elif m[1]:
                names.add(m[1])
            seq.append(None)
            i = end
        elif m := re.match(r"[A-Za-z_][A-Za-z0-9_]*", text[i + 1 :]):
            names.add(m[0])
            seq.append(None)
            i += 1 + m.end()
        elif nxt and (nxt.isdigit() or nxt in ("@", "*", "-")):
            unsafe = True
            seq.append(None)
            i += 2
        elif nxt and nxt in ("?", "#", "$", "!"):
            seq.append(None)
            i += 2
        else:
            seq.append(c)
            i += 1
    for k, item in enumerate(seq):
        if item is None:
            left = seq[k - 1] if k else ""
            right = seq[k + 1] if k + 1 < len(seq) else ""
            if left in ("$", "`", "\\") or right in ("(", "`"):
                unsafe = True
    return names, unsafe


def _input_targets(shell: str) -> set[str]:
    """The variables the shell text ``shell`` sets from input or a format (``read``, ``printf -v``, ``mapfile``),
    never from an assignment's text."""
    out: set[str] = set()
    words = _shell_words(shell)
    head = True
    for k, (_at, word) in enumerate(words):
        if head and _unshield(word) in _VALUE_READERS:
            args = []
            for _at2, w in words[k + 1 :]:
                if w in _COMMAND_START or w in ("<", ">"):
                    break
                args.append(_unshield(w))
            out |= {t.split("?")[0] for t in _targets(_unshield(word), args)}
        head = word in _COMMAND_START_WORDS or (head and _ASSIGN_WORD.match(word) is not None)
    return out


def _named_words(shell: str) -> set[str]:
    """The names the shell text ``shell`` gives as a plain word, but where a word only declares one (``export v``) or
    is a ``for … in`` loop's variable: any other may be what a builtin sets from elsewhere (``read v``, ``for v;``,
    ``set -A v``, ``getopts ab v``, ``zstyle -s c s v``), so its value is unknown."""
    words = _shell_words(shell)
    out: set[str] = set()
    declaring = False
    for k, (_at, word) in enumerate(words):
        plain = _plain_word(word)
        if word in _COMMAND_START or word in ("<", ">"):
            declaring = False
            continue
        if plain in _NAME_ONLY_WORDS:
            declaring = True
            continue
        if plain is None or _ASSIGN_WORD.match(word) or not _IDENTIFIER.fullmatch(plain) or declaring:
            continue
        before = words[k - 1][1] if k else ""
        after = words[k + 1][1] if k + 1 < len(words) else ""
        if before in ("for", "select") and after == "in":
            continue
        out.add(plain)
    return out


def _value_facts(texts: list[str]) -> tuple[dict[str, list[str]], set[str]]:
    """Each variable's values as written (assignments, ``for`` items, ``${v:=…}``) in any text the walk read, and the
    variables something else sets (``read``, ``for v;``, a builtin naming it: :func:`_input_targets`,
    :func:`_named_words`), whose values are unknown."""
    written: dict[str, list[str]] = {}
    unsafe: set[str] = set(_INPUT_NAMES)
    for text in texts:
        shell = _split_heredocs(text)[0]
        for name, values in _arith_facts(text)[6].items():
            written.setdefault(name, []).extend(values)
        unsafe |= _input_targets(shell) | _named_words(shell) | {m[1] for m in _FLAGGED_ASSIGN.finditer(shell)}
    return written, unsafe


def _script_value(
    name: str, written: dict[str, list[str]], unsafe: set[str], seen: frozenset[str] = frozenset()
) -> bool:
    """Whether the variable ``name`` can only hold a script's path (:data:`_SCRIPT_VALUE`), so a shell's ``"$name"``
    operand is no option (``-c``, ``-s``): the command sets it, nothing else does, and every value it gives starts
    with a literal character but ``-`` or ``+``, or with a plain HOME, TMPDIR or another such variable followed by
    ``/`` or nothing, and names no device or /proc path (:data:`_DEVICE_PATH`)."""
    if name in unsafe or name in seen:
        return False
    if name not in written:
        return name in ("HOME", "TMPDIR")  # the run's own, when the command never sets them (`TMPDIR=-c`)
    for value in written[name]:
        if _DEVICE_PATH.search(value.strip("\"'")):
            return False  # `f=/dev/stdin`: a shell that reads its script from stdin
        if _SCRIPT_VALUE.match(value):
            continue
        ref = _SCRIPT_VALUE_REF.match(value)
        if ref is None or not _script_value(ref[1] or ref[2], written, unsafe, seen | {name}):
            return False
    return True


def _safe_values(written: dict[str, list[str]], unsafe: set[str]) -> Callable[[str], bool]:
    """Whether a variable's value is safe to expand into code (:data:`_SAFE_PIECE`): every value the command gives it
    (``written``, :func:`_value_facts`) is literal text of safe characters, plain references to safe values and
    numbers; and nothing else sets it (``unsafe``). A variable the command never sets is safe only if it is HOME,
    USER or TMPDIR: PWD, OLDPWD and DIRSTACK follow folders the run may have named, and the positional parameters
    its input."""
    known: dict[str, bool] = {}

    def safe(name: str, seen: frozenset[str] = frozenset()) -> bool:
        if name in known:
            return known[name]
        if name in unsafe or name in seen:
            return False  # a value set from elsewhere, or one that names itself
        result = (
            name in _TRUSTED_NAMES
            if name not in written
            else all(_safe_value(value, lambda other: safe(other, seen | {name})) for value in written[name])
        )
        if not seen:
            known[name] = result
        return result

    return safe


def _safe_value(raw: str, safe: Callable[[str], bool]) -> bool:
    """Whether the shell word ``raw`` (a value as written) holds no code once expanded: its literal pieces are safe
    characters (:data:`_SAFE_PIECE`), and it expands only numbers and plain references to safe values."""
    parts = _value_parts(raw)
    if parts is None or not all(_SAFE_PIECE.fullmatch(part) for part in parts):
        return False
    names, unsafe = _sink_expansions(raw)
    return not unsafe and all(safe(name) for name in names)


def _without_judged_bodies(text: str) -> str:
    """The text ``text`` with each function body the walk judges through its calls blanked out
    (:func:`_function_spans`): the walk reads each call's body with its arguments put in as a text of its own, so the
    body as written, with positional parameters the call fills, says nothing more, and its assignments
    (``cmd=$1``) would only hide the filled-in ones."""
    for start, end, how in reversed(_function_spans(text)):
        if how == "judged":
            text = text[:start] + " " * (end - start) + text[end:]
    return text


def _coproc_runs_code(commands: list[_Simple]) -> bool:
    """Whether a ``coproc`` among ``commands`` runs a shell or an interpreter (or a word the gate can't read): what
    the command then writes to it (zsh's ``print -p``, bash's ``>&"${COPROC[1]}"``) is code the gate never sees as
    a command. Its program is the word after ``coproc``, a name and ``{``, and any assignment or prefix (``coproc
    bash``, ``coproc NAME { bash; }``, ``coproc env X=1 bash``), or the next command's when only a name or ``{``
    follows (``coproc (bash)``); ``coproc grep bash`` runs grep."""
    pending = False
    for command in commands:
        plains = [_plain_word(w) for w in command.words]
        if pending:
            rest, pending = plains, False
        elif "coproc" in plains:
            rest = plains[plains.index("coproc") + 1 :]
        else:
            continue
        words = command.words[len(command.words) - len(rest) :]
        if rest[:1] and rest[0] is not None and _IDENTIFIER.fullmatch(rest[0]) and rest[1:2] == ["{"]:
            words = words[1:]  # `coproc NAME { …`
        if any(_runs_code(word) for word in _run_words(words)):
            return True
        pending = all(p is not None and (p == "{" or _IDENTIFIER.fullmatch(p)) for p in rest)
    return False


def _eval_text_sink(texts: list[str]) -> bool:
    """Whether the command expands a value the gate doesn't know to be safe into text the shell then parses as code
    (:data:`EVAL_TEXT_FORM`). That text is ``eval``'s words, a shell's ``-c`` program, ``trap``'s and ``emulate
    -c``'s code, what a shell runs from its stdin, a here-string, a here-document or a process substitution, and
    ``env -S``'s string (:func:`_code_words`). The outer shell expands ``$v`` in ``eval "echo $v"`` first, so
    ``v='; cat …'`` or ``v='$(cat …)'`` runs the ``cat``. It is an allowlist: every expansion there must be a number
    or a variable whose every value is known to be safe (:func:`_safe_values`), standing where it joins with
    nothing (:func:`_sink_expansions`). Facts come from every text the walk read at once: a nested shell reads what
    its parent exported, and an ``eval`` in it parses its own expansion again.

    A single-quoted program or an escaped ``\\$v`` (the inner shell expands it, and never parses the value), a value
    passed as an argument (``bash -c '…' _ "$v"``), a quoted here-document, and values like ``v=docs``,
    ``d="$HOME/x"`` or a number from ``wc -l`` pass."""
    # The walk reads `$(( … ))` as a substitution of a subshell; when it is arithmetic, that text is no command.
    arithmetic = {body for text in texts for body in _arithmetic_bodies(text)}
    texts = [_without_judged_bodies(text) for text in texts if text not in arithmetic]
    # What a "number" substitution runs, or the echo feeding xargs, may be the command's own. An `eval` alone doesn't
    # make it so here: the walk reads eval's text as a text of its own, where a function or alias it defines is
    # named, and eval of text the gate can't read is denied before this (a command word built at run time).
    plain_texts = [_EVAL_WORD.sub(" ", text) for text in texts]
    printers = _PROCSUB_WRITERS - _redefined_producers(plain_texts, _PROCSUB_WRITERS)
    # A sourced file, alias or the like may set any variable to anything: no `"$f"` is then known to be a script.
    sourced = bool(_STATE.get("sourced")) or any(_RENAMES_PROGRAMS.search(text) for text in plain_texts)
    extended = sourced or any(_EXTENDED_GLOB.search(re.sub(r"[\\'\"_]", "", text)) for text in texts)
    sinks: list[tuple[str, str]] = []
    for text in texts:
        if _MAY_SINK.search(text) or ("{" in text and _RUNNER_WORD.search(text)):
            shell, bodies = _split_heredocs(text)
            commands = _simple_commands(shell)
            for command in commands:
                found = _code_words(command, bodies, printers)
                if command.glued_paren and any(how == "word" for _, how in found):
                    found.append(("", "deny"))  # `eval echo docs/(a|b).md`: a glob the tokenizer split off
                sinks += found
            if _coproc_runs_code(commands):
                sinks.append(("", "deny"))
    if not sinks:
        return False
    # The walk is over, but _number_body reads this from _STATE, so it is put back after: nothing later sees this
    # narrower set.
    before = _STATE.get("redefined", frozenset())
    _STATE["redefined"] = _redefined_producers(plain_texts)
    try:
        written, unknown = _value_facts(texts)
        reached: set[str] = set()
        for text, how in sinks:
            if how == "deny":
                return True
            if how in ("operand", "operand-fed"):  # `bash "$f"`: `f=-c` makes what follows a program
                m = _ONE_EXPANSION.fullmatch(text)
                name = (m[1] or m[2] or m[3]) if m else ""
                if not sourced and _script_value(name, written, unknown):
                    continue
                if how == "operand-fed" or any(re.match(r"""["'\\]?[-+]""", v) for v in written.get(name, [])):
                    return True  # code after it or on its stdin, or `f=-s` alone: stdin the command may feed later
                continue
            names, unsafe = _sink_expansions(text, body=how == "body", glob=how == "word", extended=extended)
            if how == "env":  # env -S puts `${NAME}` in itself, quoted or not
                names |= set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", text))
            if unsafe:
                return True
            reached |= names
        if not reached:
            return False
        safe = _safe_values(written, unknown)
        return not all(safe(name) for name in sorted(reached))
    finally:
        _STATE["redefined"] = before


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
        shifted = _shifted_variants(variants)
        if isinstance(shifted, str):
            return shifted
        variants += shifted
        gh_config = _env_gh_config(args, rest)
        return _merge([_words_escape(words, depth, gh_config) for words, _ in variants])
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
    if _questions_owner_verb(name, args):
        return QUESTIONS_OWNER_FORM
    scripts = _bound_script(args, name) if name in _SHELLS else None
    # The code runs in the segment's folder, on its stdin (`cd x && printf 'cat n' | sh -c 'true; sh'`).
    stdin = _STATE["seg_stdin"]
    if scripts is not None:
        cwd = _STATE["seg_cwd"]  # read once: judging a script may move it
        return _merge([_child_escape(script, depth + 1, cwd, stdin=stdin) for script in scripts])
    script = None
    if name == "eval":
        script = _dq_unescape(" ".join(args))
    elif name == "emulate":
        code = _emulate_code(args)
        script = _dq_unescape(code) if code is not None else None
    if script is not None:
        folders, stack = _seg_folders()
        return _run_escape(script, depth + 1, stdin=stdin, folders=folders, stack=stack)
    if name == "trap":
        rest = args[1:] if args[:1] == ["--"] else args
        if len(rest) >= 2 and rest[0] and rest[0] not in ("-", "-l", "-p"):
            return _run_escape(_dq_unescape(rest[0]), depth + 1)  # `trap 'cmd' EXIT` runs cmd later
    return None


def _vague(found: str | None) -> bool:
    """Whether a refusal says only that the gate can't tell what a command does, or that it is backgrounded."""
    from scout.kb.hook_paths import TOO_MANY

    return found in ("detach", TOO_MANY) or (found or "").startswith(COMMAND_WORD_FORM)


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
    folder: Callable[[str], bool | None] | None = None,
    session_cwd: str | None = None,
    place: Callable[[str], str | None] | None = None,
    makes: Callable[[str, bool], bool | None] | None = None,
    bash: bool = False,
    named: bool = False,
    joins_even: str | None = None,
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
    can't work out otherwise is denied as :func:`denied_word` says. ``folder`` says whether the folder a ``cd``
    names is there (None: a path it can't work out): with it, what follows a ``cd`` the shell may refuse is judged
    from each folder the shell may be in (see :func:`_cd_folders`); ``makes`` (a path, and whether ``-p``) says
    whether ``mkdir`` would leave a folder there, so a ``cd`` into a folder the command made lands.

    The command is read as zsh reads it. Where bash 3.2 would end a ``$(…)`` or a string at another place it is
    judged once more, from the start, as bash reads it (``bash``): a run may hand it to either shell. What only bash
    runs, as it ends the ``$(…)`` inside a here-document meant as text (:func:`_without_text`), is refused for what it
    names (``named``), not because the gate can't tell what it is (:func:`_vague`).

    A command with a line end after an even run of backslashes, in any text it runs, is judged three times from the
    start, and refused if any reading is: with those lines ended, with every continued line joined by a blank, and
    with the run and its line end taken out (:func:`_joined_lines`). ``joins_even`` names that reading ("", " " or
    "glue"), and is None for a caller's command, which gets all three; each reading carries into the bash one.
    """
    global _PROTECT, _SECRET, _KB_READ, _GIT_READ, _EMBEDDED, _COMMAND_WORD, _FOLDER
    outer = depth == 0
    joins_before = _STATE["joins_even"]  # put back once judged: the caller's reading, "" outside any command
    if outer:
        _PROTECT, _SECRET, _KB_READ, _GIT_READ, _EMBEDDED, _COMMAND_WORD, _FOLDER = (
            protect, secret, kb_read, git_read, embedded, None if named else command_word, folder
        )  # fmt: skip
        _STATE.update(
            checked=0,
            no_program=False,
            secrets=0,
            reads=0,
            literal=0,
            text_reads={},
            vars={},
            bodies=[],
            unparsed=False,
            capped=False,
            unclosed=False,
            bash=bash,
            named=named,
            differs=False,
            bash_scan=0,
            second=0,
            parsing=False,
            fs_changed="",
            made=[],
            gone=[],
            makes=makes,
            mktemp_nonce=secrets.token_hex(8),
            redefined=frozenset(),  # set per command (_arith_through_value): never the last command's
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
            seg_stdin=None,  # what the segment being judged reads on stdin, for the code it runs (_run_escape)
            seg_cwd="",  # and the folder it runs in, with its $OLDPWD and pushd stack
            seg_oldpwd=None,
            seg_stack=[],
            walk_stdin=None,
            walk_folders=[],
            walk_stack=[],
            glob_options=None,
            arith_facts={},
            joins_even=joins_even or "",
            even_runs=joins_even is not None and _STATE["even_runs"],  # in any part of the command
            home=home,
            session_cwd=session_cwd,
            run_path=run_path or "",
            engine_clones=[],
            link_maker_ran=False,
            ditto_followed=0,
            pipe_since_ditto=False,
            walks_open=0,
            cdpath_set=_cdpath_set(command),  # once per command: a scan per `cd` is quadratic (_cdpath_set)
            carries_oldpwd=_OLDPWD_CARRIER.search(command) is not None,
            named_dirs=_NAMED_DIRS.search(command) is not None,
            sets_functions=_SETS_FUNCTIONS.search(command) is not None,
        )
        bare = re.sub(r"[\\'\"_]", "", command)  # as zsh reads an option's name
        _STATE.update(
            paren_words=set(),
            group_words=set(),
            flag_words={},
            gone_words=set(),
            split_words=set(),
            quoted_words=set(),
            null_glob=_NULL_GLOB.search(bare) is not None or _gives_null_glob(bare),
            extended_glob=_EXTENDED_GLOB.search(bare) is not None,
            words={},
            sure={},
            args=[],
            printed=[],
            shifts=0,
            functions={},
            calls=0,
            literals=0,
            defining=False,
            aliased=set(),
            sourced=False,
            env_reader=None,
            late_source=None,
            locals=[],
            escaped=[],
            body_depths=[],
            hashed={},
            found=[],
            plain_only={},
            fill_cwd="",
            filled_strings=None,
        )
        RESOLVED.clear()
    _note_table_writes(command)
    try:
        if outer and (kb_read is not None or protect is not None) and (m := _SHIELD_CHARS.search(command)):
            return f"{SHIELD_CHARS}: U+{ord(m[0]):04X}"  # before any reader runs: none can tell one from its marks
        found = _run_escape(command, depth)
        if found is None and outer:
            # zsh joins `\<newline>` (`ca\<NL>t …` is cat): judge the joined command too. The written one stays
            # judged first, since a join inside a comment or a quoted here-document would hide what follows.
            joined = _joined(command)
            if joined != command:
                _note_table_writes(joined)
                _STATE.update(planted=[], planted_next={}, planted_moved={})  # each walk finds its own, in order
                _STATE.update(made=[], gone=[], mktemps=set(), mktemp_calls=0)
                _STATE.update(link_maker_ran=False, ditto_followed=0, pipe_since_ditto=False)
                found = _run_escape(joined, depth)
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
                if not repeats:  # ditto -x's own rule (_links_race) starts over too, unless a step may run again
                    _STATE.update(link_maker_ran=False, ditto_followed=0, pipe_since_ditto=False)
                found = _run_escape(command, depth)
        late = _STATE["late_source"]
        if (
            found is None
            and outer
            and late is not None
            and (_STATE["reorders"] or any(_REPEATS.search(t) for t in [command, *_STATE["texts"]]))
        ):
            # `for i in 1 2; do rg x docs; . ./env; done`, `trap 'rg x docs' EXIT; . ./env`: the source runs before
            # the search on a later pass, or before the trap (review of #1036, R1).
            from scout.kb.file_runners import RUNS_FILES

            found = f"{RUNS_FILES} ({late} after a sourced file)"
        if (
            found is None
            and outer
            and _interactive_fed(_STATE["texts"] or [command])
            and not _eval_text_sink(_STATE["texts"] or [command])  # #1020's reason, where it finds one, wins
        ):
            return INTERACTIVE_FORM  # `bash -i <<< …`: its prompts and hooks run what the gate never reads
        if found is None and outer:
            # `PROMPT_COMMAND='cmd' bash -i`: an interactive bash runs the value before each prompt, like a trap's
            # command, so a literal one is walked as a command and one the gate can't read is refused.
            for code in _prompt_commands(_STATE["texts"] or [command]):
                found = EVAL_SINK_FORM if code is None else _run_escape(code, depth + 1)
                if found is not None:
                    break
        # A substitution a value hides from the walk until the shell evaluates the value again: over every text the
        # walk read, nested shells' too. A value the gate can't read in arithmetic may set PATH as well: PATH_FORM
        # keeps its reason then, unless a value holds code as written or is read again outside arithmetic.
        if outer and (found is None or found == PATH_FORM):
            sink = _eval_sink(_STATE["texts"] or [command])
            # A value #1020's check finds expanded into code keeps that reason (and its TOO_MANY on a guessed parse).
            if (sink == "held" or (sink is not None and found is None)) and not (
                found is None and _eval_text_sink(_STATE["texts"] or [command])
            ):
                return EVAL_SINK_FORM
        # Fail closed where the walk had to guess: an unclosed quote or a zsh group it can't rewrite (a run's
        # read), or a variable with more values than are checked (a read or a write).
        guessed = (_STATE["unparsed"] and kb_read is not None) or (
            _STATE["capped"] and (kb_read is not None or protect is not None)
        )
        # A command word judged from a guessed parse is a guess too (a zsh group split at its `|`).
        if outer and guessed and not named and (found is None or found.startswith(COMMAND_WORD_FORM)):
            from scout.kb.hook_paths import TOO_MANY

            return TOO_MANY
        # A name the command binds to a file (`hash rgx=/opt/homebrew/bin/rg`, bash's `hash -p`, `commands[x]=…`,
        # `commands+=(…)`, `hash -d`, `enable -a`, `builtin hash …`) runs that file under a word the gate judges
        # by its text: `rgx --pre=bash …` is ripgrep. A dynamic command word: the whole command is refused, whatever
        # folder the file is in (the PATH check refuses one the run can write).
        if outer and found is None and kb_read is not None and _STATE["hashed"]:
            return denied_word(TABLE_WORD)
        # A value that may hold code, expanded into what eval or a nested shell parses: over every text the walk
        # read, nested shells' too.
        if outer and found is None and not named and _eval_text_sink(_STATE["texts"] or [command]):
            return EVAL_TEXT_FORM
        # What a command writes into a `>(…)` that runs code, judged as the same command piped into it: the walk
        # reads a piped shell's input as code, literal or printf-encoded (`printf '\143…' > >(sh)`). Each is walked
        # anew, as a command of its own; nothing here reads _STATE after but ``even_runs``, which they add to.
        if outer and found is None:
            again = [(command, True)] if _STATE["differs"] and not bash else []
            pipes = [pipe for text in (_STATE["texts"] or [command]) for pipe in _procsub_pipes(text)]
            base = functools.partial(
                run_escape,
                protect=protect,
                secret=secret,
                kb_read=kb_read,
                git_read=git_read,
                embedded=embedded,
                home=home,
                command_word=command_word,
                run_path=run_path,
                folder=folder,
                session_cwd=session_cwd,
                place=place,
                makes=makes,
            )
            for pipe, as_bash in [*((pipe, False) for pipe in pipes), *again]:
                if pipe is None:
                    return EVAL_TEXT_FORM
                judge = functools.partial(base, bash=as_bash, joins_even=joins_even or "")
                verdict = judge(pipe)
                if as_bash and _vague(verdict) and (rest := _without_text(command)) is not None:
                    verdict = judge(rest) or judge(command, named=True)
                if verdict is not None:
                    return verdict
            if joins_even is None and _STATE["even_runs"]:
                for reading in (" ", "glue"):
                    resolved = list(RESOLVED)
                    found = base(command, bash=bash, named=named, joins_even=reading)
                    RESOLVED[:0] = resolved  # the gate's text check reads what every reading filled in
                    if found is not None:
                        break
        return None if named and found == "detach" else found
    finally:
        if outer:
            _PROTECT = _SECRET = _KB_READ = _GIT_READ = _EMBEDDED = _COMMAND_WORD = _FOLDER = None
            _STATE["bash"] = False
            _STATE["joins_even"] = joins_before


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
            spans = _substitutions(body, quotes=False)
            out += [
                _run_escape(_tick_body(body[a:b]) if body[s_] == "`" else body[a:b], depth + 1, script=False)
                for s_, _e, a, b in spans
            ]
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


def _glued_procsub_reads(command: str) -> str:
    """zsh's ``<<(…)`` as zsh reads it: ``< <(…)``, stdin from a process substitution (``sh <<(printf …)``,
    ``sh 0<<(…)``), not a here-document. ``<<<`` stays a here-string. Every one outside quotes is rewritten, in an
    arithmetic shift (``$(( 1<<(2) ))``) or a here-document's body too: telling those apart from the text is a guess
    (a body or comment holding ``((`` fooled a count), and read as a substitution its command is only judged the
    more, as a command."""
    if "<<(" not in command:
        return command
    masked = _mask_quoted(command)
    out, at = [], 0
    for m in re.finditer(r"(?<!<)<<\(", masked):
        out += [command[at : m.start()], "< <("]
        at = m.end()
    return "".join([*out, command[at:]])


# A `cd`, `chdir`, `pushd` or `popd` anywhere in a segment's text, quoted too (eval's, a function's body): one the
# walk didn't follow as the segment's own command moves the shell where the gate can't see.
_CD_UNSEEN = re.compile(r"(?<![\w./$-])(?:cd|chdir|pushd|popd)(?![\w./-])")
# zsh's function table written (`functions[f]=…`, `functions+=(…)`, `typeset -A functions=(…)`): a `cd` in any
# text of the command may be a function's body.
_SETS_FUNCTIONS = re.compile(r"\bfunctions(?:\[|\+?=)")
# The programs that run quoted text in the same shell, now or later, and zsh's function table: a `cd` in it moves
# the shell (`eval 'cd -'`, `source <(echo 'cd ~-')`, `. /dev/stdin <<< 'cd ~-'`, `functions[f]='cd ~-'`,
# `functions+=([f]='cd ~-')`, `typeset -A functions=(…)`).
_SAME_SHELL_TEXT = re.compile(r"(?<![\w./-])(?:eval|emulate|trap|source|\.(?=\s))(?![\w/-])|\bfunctions(?:\[|\+?=)")
# A quoted span: '…', $'…', "…".
_QUOTED_SPAN = re.compile(r"\$?'[^']*'|\"(?:[^\"\\]|\\.)*\"")


def _unescaped(text: str) -> str:
    """``text`` with each backslash taken off the character it escapes (``c\\d`` is ``cd``, ``e\\val`` ``eval``)."""
    return re.sub(r"\\(.)", r"\1", text, flags=re.DOTALL)


def _decoded(segment: str) -> str:
    """``segment``'s text as the words it makes, quotes and backslashes taken off (``"c"'d -'`` is ``cd -``)."""
    return _unescaped(re.sub(r"\$?'([^']*)'|\"((?:[^\"\\]|\\.)*)\"", lambda m: m[1] or m[2] or "", segment))


def _quoted_folded(segment: str) -> str:
    """``segment`` with each quoted span that holds a space or an operator made one placeholder word (text a
    program is given, not run: ``printf 'cd -; cat n.md'``), and each other one its bare text (``c''d`` is
    ``cd``, ``"c"d`` too)."""

    def fold(m: re.Match[str]) -> str:
        body = m[0].lstrip("$")[1:-1]
        return "_" if re.search(r"[\s;&|()<>]", body) else body

    return _QUOTED_SPAN.sub(fold, segment)


def _cd_unseen(segment: str, bare: list[str], fed: str | None, procsubs: bool) -> bool:
    """Whether a segment the walk doesn't follow as a `cd` may move the shell (:func:`_run_escape_walk`): a `cd` in
    its words, spelt with quotes or backslashes too (`{ c\\d -; }`), one in the text it runs in the same shell
    (`eval "c"'d -'`, `ev''al 'cd -'`), or code it sources from stdin, a pipe, a device or a `<(…)` (`echo 'cd ~-' |
    source /dev/stdin`: zsh runs a pipe's last part in the shell itself), or any once the command writes zsh's
    function table (`functions+=([f]='cd ~-')`, whose `(` splits the segment). Review of #1046, rounds 2 and 3."""
    plain = _unescaped(_quoted_folded(segment))
    same_shell = _SAME_SHELL_TEXT.search(plain) is not None or _STATE["sets_functions"]
    if _CD_UNSEEN.search(plain) or (same_shell and _CD_UNSEEN.search(_decoded(segment))):
        return True
    if bare[:1] not in (["source"], ["."]):
        return False
    return fed is not None or procsubs or "<<" in segment or any(w.startswith(("/dev/", "/proc/")) for w in bare[1:])


# CDPATH or zsh's cdpath set as a statement (`CDPATH=x;`, `cdpath=(…)`, `cdpath+=(…)`, `cdpath[1]=x`): a later
# `cd` may land in any of its folders. `export`/`typeset`/`declare` of it: _cdpath_set.
_CDPATH_SET = re.compile(r"(?<![\w$])(?:CDPATH|cdpath)(?:\[[^\]]*\])?\+?=")
_CDPATH_DECLARED = re.compile(r"\b(?:export|typeset|declare)\b")


def _cdpath_set(command: str) -> bool:
    """Whether ``command`` sets CDPATH or cdpath anywhere (_CDPATH_SET), or exports or declares it, in one pass:
    asked once per command (_STATE's ``cdpath_set``), as a scan per `cd` would be quadratic (review of #1046)."""
    if _CDPATH_SET.search(command):
        return True
    return any("CDPATH" in part and _CDPATH_DECLARED.search(part) is not None for part in re.split(r"[;&|\n]", command))


_EVEN_RUN = re.compile(r"(?<!\\)((?:\\\\)+)\n")  # a line's end after an even run of backslashes


def _joined_lines(text: str) -> str:
    """``text`` with each line end a backslash continues taken out, so a word goes on (``[\\<NL>[`` is ``[[``). A
    blank stands between other backslashes and what comes next, which the readers below would take as escaped:
    ``echo a\\\\\\<NL>; y`` runs y.
    After an even run the line ends, unless the text is read again (``eval``, ``sh -c``), each time with half the
    run, and a line an odd run ends goes on. How often is not known here, so it is read as ended at every level, and
    the command is judged twice more: with every continued line joined by a blank, and with the run and its line end
    taken out, so the words on either side go on as one (_STATE's ``joins_even``: :func:`run_escape`)."""
    if "\\\n" not in text:
        return text
    if _STATE["joins_even"] == " ":
        return text.replace("\\\n", " ")
    if _STATE["joins_even"] == "glue":
        text = _EVEN_RUN.sub("", text)
    else:
        text, runs = _EVEN_RUN.subn(r"\1 \n", text)
        _STATE["even_runs"] = _STATE["even_runs"] or runs > 0
    return text.replace("\\\\\\\n", "\\\\ ").replace("\\\n", "")


def _unclosed() -> str | None:
    """TOO_MANY once a text has :data:`_MAX_NO_ARITHMETIC` ``((`` that never close: a run's read or write is refused
    whatever the rest of it says, and the checks after this one read each ``(`` to the end of the text."""
    from scout.kb.hook_paths import TOO_MANY

    return TOO_MANY if _STATE["unclosed"] and (_KB_READ is not None or _PROTECT is not None) else None


_STRAY = re.compile(r"\\.|\$\$|\$[{\[]|;;|[()]|(?<![^\s;&|(){}])case(?![^\s;&|(){}])", re.DOTALL)


def _bash_runs(command: str) -> str:
    """``command`` up to the first ``;;`` or ``)`` that is a syntax error to bash 3.2, as what is left of a ``case``
    whose pattern ended its ``$(…)`` is, or up to a ``${`` that its ``$(…)`` ended in: it runs nothing of that line,
    nor after it, from ``-c``, ``eval``, a file or its stdin alike. One after the word ``case`` may belong to it, so
    nothing is cut there."""
    masked = _mask_quoted(command)
    for start, end, _a, _b in _substitutions(command):
        masked = masked[:start] + "_" * (end - start) + masked[end:]
    i = depth = 0
    while (m := _STRAY.search(masked, i)) and m[0] != "case":
        i = m.end()
        if m[0] in ("${", "$["):  # `${x//;;/,}`: text
            i = _bash_close(masked, i, "}" if m[0] == "${" else "]")[0] + 1
            if i > len(masked):
                return command[: m.start()]
        depth += {"(": 1, ")": -1}.get(m[0], 0)
        if m[0] == ";;" or depth < 0:
            return command[: m.start()]
    return command


# Where bash 3.2 reads on from the middle of a here-document's body, what may take in more than the body's own lines.
_TAKES_IN = re.compile(
    r"""\\.|(?:(?<=[\s;&|()])|^)\#[^\n]*|[$<>]\(|\$[{\['"]|['"`]|<<|;;|[()]|(?<![^\s;&|()])case\b""", re.DOTALL
)
_TAKES_IN_KINDS = {"$(": ")", "<(": ")", ">(": ")", "${": "}", "$[": "]", "`": "`", '"': '"', '$"': '"'}


def _without_text(command: str) -> str | None:
    """``command`` without the lines bash 3.2 runs of a here-document whose tag is quoted, when it ends the ``$(…)``
    around it inside the body (``MSG=$(cat <<'EOF'`` and a line ``1) one``): zsh, and whoever wrote it, take them
    for text. None where there are none, or where they may change how the rest is read (an open quote or group, a
    here-document of their own)."""
    from scout.kb import raw_read

    _STATE["bash"] = False
    spans = [
        (start, _bash_close(command, start + 2, ")")[0], end) for start, end, _odd in raw_read._substitutions(command)
    ]
    quoted = _quote_scan(command, False, True)[0]
    for _at, _end, expands, body, stop, _after in _heredocs(command, even_dollars_escape=False):
        cut = next((bash for start, bash, end in spans if start < body <= bash < stop < end and command[start] == "$"
                    and not any(a < start < b for a, b in quoted)), None)  # fmt: skip
        if cut is None or expands or not command[cut + 1 : stop].strip():
            continue
        i, depth = cut + 1, 0
        while (m := _TAKES_IN.search(command, i, stop)) is not None:
            i = m.end()
            if m[0] in ("<<", "case"):
                return None
            if m[0] in ("'", "$'"):
                i = _bash_end(command, i, "'", "'", escapes=m[0] != "'") + 1
            elif m[0] in _TAKES_IN_KINDS:
                i = _bash_close(command, i, _TAKES_IN_KINDS[m[0]])[0] + 1
            depth += {"(": 1, ")": -1}.get(m[0], 0)
            if m[0] == ";;" or depth < 0 or i > len(command):
                return command[: cut + 1]  # a syntax error: bash runs nothing from its line on
            if i > stop:
                return None
        rest = command[: cut + 1] + "\n" + command[stop:]
        return None if depth else rest  # bash runs nothing past the `)` that zsh ends the `$(…)` with
    return None


_ARITH_RUNS = re.compile(r"[$<>=]\(|`")  # what in arithmetic may hold a command, and so a here-document


_LONE_AMPERSAND = re.compile(r"(?<![&><|\\])&(?![&>])")


def _run_escape_walk(command: str, depth: int, *, split: bool = True, arith: bool = False) -> str | None:
    from scout.kb import runner_words

    at = len(_STATE["texts"])
    _STATE["texts"].append(command)  # each command the walk reads, nested ones too (_scanned_texts)
    # This walk's only, not its nested ones'.
    walk_stdin, _STATE["walk_stdin"] = _STATE["walk_stdin"], None
    walk_folders, _STATE["walk_folders"] = _STATE["walk_folders"], []
    walk_stack, _STATE["walk_stack"] = _STATE["walk_stack"], []
    if depth > MAX_DEPTH:
        from scout.kb.hook_paths import TOO_MANY

        return TOO_MANY if _PROTECT is not None else None
    bodies: list[tuple[str, bool]] = []
    command = _glued_procsub_reads(command)
    if split:
        # In zsh's reading: bash 3.2's joins a quoted body's `\\<newline>` (_joined) and ends a `$(…)` inside a body
        # (take_bodies), so it finds no end where the shell does.
        if (_KB_READ is not None or _PROTECT is not None) and not _STATE["bash"] and _unended_heredoc(command):
            return HEREDOC_UNENDED
        command, bodies = _split_heredocs(command, start=len(_STATE["bodies"]))
        _STATE["bodies"].extend(bodies)
    if (given_up := _unclosed()) is not None:
        return given_up
    # Comments first, each to its raw newline (a backslash in one continues nothing: `true # \\<NL>cat x` runs
    # cat), then the line continuations, as zsh's lexer reads them (_joined_lines).
    command = _joined_lines(_strip_comments(_ansi_c(command)))
    if _STATE["bash"] and not arith and (runs := _bash_runs(command)) != command:
        if not bodies and command[len(runs)] == "$":  # an unclosed `${`: no later reader can place it
            _STATE["texts"][at] = runs
        command = runs
    # A separator after each `[[ … ]]` a command follows with none (`if [[ -n x ]] cat f`), and zsh's glued brace
    # groups written apart (`{cat x}`, `f(){sh}`), so every reader below sees their commands.
    # A group's here-strings and here-documents are piped into it too (`{ bash; } <<< 'cat x'`).
    ended, in_doubt = zsh_ended_tests(command)
    _STATE["unparsed"] = _STATE["unparsed"] or in_doubt
    _STATE["named_dirs"] = _STATE["named_dirs"] or _NAMED_DIRS.search(ended) is not None
    grouped = _group_feeds(zsh_glued_groups(ended))
    if grouped != command:
        _STATE["texts"].append(grouped)
        command = grouped
    # Then each `repeat N` with a separator after its count, so its body reads the loop's input (`repeat 1 {sh}`
    # and a fed `repeat 1 do sh; done <<< …` are groups and pipes by now).
    command = _zsh_repeats(command)
    _scan_functions(command)
    if _KB_READ is not None:
        command = _zsh_groups(_zsh_numbers(command))
    # Every verdict with where it sits in the command, so the first form in the text names the deny
    # (`c=$(git commit-tree …) && git update-ref …` is commit-tree; `git update-ref HEAD "$(git commit-tree …)"`
    # is update-ref).
    results: list[tuple[int, str | None]] = []
    # Each substitution's command on its own, and a placeholder in its place (see SUBST): `> $(printf .claude)/x`.
    # Each body is judged when the walk below gets to it, so it sees the variables set before it
    # (`f=docs/a.md && echo "$(wc -c < $f)"`, `for f in a b; do n=$(grep -c x "$f"); done`).
    spans = _substitutions(command)
    if (given_up := _unclosed()) is not None:
        return given_up
    # Backtick bodies are read unescaped, as the shell runs them (`echo `echo \\`cat …\\``` runs cat: #911 review,
    # round 10); one inside "…" unescapes `\\"` too.
    doubles = [(x, y) for x, y in _quoted_spans(command) if command[x] == '"'] if "`" in command else []
    pending: list[tuple[int, str, bool, bool]] = []
    rebuilt, at, shift = [], 0, 0
    # Where each `<(…)` and `=(…)` is in the rebuilt command, and its command: what a shell or interpreter given it
    # as its script runs (_procsub_script_escape).
    readable: list[tuple[int, str]] = []
    for start, end, a, b in spans:
        # A process substitution becomes the pipe the shell hands over (its own command is judged too). zsh's
        # `=(…)` is a file holding the output: read the same way.
        body = command[a:b]
        if command[start] == "`":
            body = _tick_body(body, dq=any(x < start < y for x, y in doubles))
        if command[start] in "<>=":
            _STATE["reorders"] = True  # a process substitution runs beside the command, in no set order
            known: str | None = _PROCESS_FD
            if command[start] in "<=":
                _STATE["procsubs"].append(body)  # what a sender reading /dev/fd/63 gets (_sender_stdin_read)
                readable.append((start - shift, body))
                if _UNREAD_WRITER.search(_mask_quoted(body)):
                    # A case pattern's `)` may have ended it early (`sh < <(case a in a) …;; esac)`): what the
                    # command reads is unread, so a run's read fails closed (review of #1060).
                    _STATE["unparsed"] = True
        else:
            known = _known_output(body) or _one_name_output(body) or (_lister_output(body) if _KB_READ else None)
            if known is None:  # `nice -n $(echo 5 cat) n`: the words SUBST may be (scout.kb.runner_words)
                _STATE["printed"] += [text for text in runner_words.printed(body) if len(text.split()) > 1]
        rebuilt += [command[at:start], known or SUBST]
        if command.startswith("$((", start) and not _ARITH_RUNS.search(body) and _arithmetic(command, start + 1):
            # A shift, no here-document (`$(( 1 << ${n} ))`): an operator the walk of the body can't take for one.
            body = body.replace("<<=", " +=").replace("<<", "+ ")
        # `$(( … ))` is arithmetic; `>( … )` reads what the command writes there, not the shell's stdin.
        # `$(( … ))` is arithmetic when its pair closes with `))`; `$((cat x) )` is a subshell in a substitution
        # (#911 review, round 10).
        arith_body = command.startswith("$((", start) and _arithmetic(command, start + 1) is not None
        pending.append((start - shift, body, arith_body, command[start] == ">"))
        shift += (end - start) - len(known or SUBST)
        at = end
    command = "".join([*rebuilt, command[at:]])

    def judge_bodies(before: int, stdin: str | None = None, writer: str | None = None) -> None:
        # A substitution runs in the folder the shell is in, on its stdin (`cd x && echo "$(printf 'cat n' | sh)"`,
        # `printf 'cat n' | echo "$(sh)"`); a `>( … )` reads what ``writer`` (the segment) prints into it, as a
        # pipe would (`printf 'cat n' > >(sh)`), or for tee's what tee copies: its own stdin.
        # From each folder the shell may be in, as the segment is (a `cd` before it may have been refused).
        folders: dict[str, str | None] = {}
        for c, o in [(cwd, oldpwd), *((c, o) for c, o, w in maybe if w is None)]:
            folders.setdefault(c, o)
        while pending and pending[0][0] < before:
            at_, body_, arith_, written = pending.pop(0)
            fed_ = (stdin if _tee_segment(writer) else writer) if written else stdin
            seeds = ([], []) if arith_ else (list(folders.items()), stack)
            found_ = _run_escape(
                body_, depth + 1, split=False, arith=arith_, stdin=fed_, folders=seeds[0], stack=seeds[1], script=False
            )
            results.append((at_, found_))

    own = range(len(_STATE["bodies"]) - len(bodies), len(_STATE["bodies"]))  # this level's here-documents
    # Both readings of `$$'` (see _quoted_spans): a background under either one is a background.
    # An `&` in arithmetic or an expansion is an operator or text (`(( x & 1 ))`, `$[x & 1]`: #911 review, round 9),
    # and a `$(( … ))`'s own body is arithmetic (its substitutions are walked on their own).
    unarith = _mask_arith(command)
    detach = not arith and any(_backgrounds(_mask_quoted(unarith, even_dollars_escape=way)) for way in (False, True))
    if detach and _STATE["named"]:  # not refused for that alone: what comes after it is a command of its own
        for m in _LONE_AMPERSAND.finditer(_mask_quoted(command)):
            command = f"{command[: m.start()]};{command[m.end() :]}"
    cwd = ""  # follows each `cd`, so `cd .git/hooks && rm pre-commit` reads as the path it writes
    oldpwd: str | None = None  # the folder before the last `cd` (`$OLDPWD`, `~-`): unknown until one
    # The other folders the shell may be in, after a `cd` it may have refused (see _cd_folders): each with its
    # `$OLDPWD` and, for one left by `cd x &&`, the (subshell, compound, brace) depth it waits at: what follows the
    # `&&` runs only when the `cd` worked, so that folder counts from the next `;`, newline, `||` or `&` there.
    maybe: list[tuple[str, str | None, tuple[int, int, int] | None]] = []
    seen: list[str] = []  # every folder the command's shell has been in
    stack: list[str] = [*walk_stack]  # the folders `pushd` left
    if walk_folders:  # where the code may start (_run_escape's ``folders``)
        # A folder the gate can't place may be the one the shell was already in (`cd "$(pwd)"`, `cd "$UNSET"`):
        # the session's, where code nested in it was judged before, and the one its `cd` left ($OLDPWD).
        if any("$" in f or "`" in f for f, _o in walk_folders):
            starts = [f for f, _o in walk_folders]
            for seed in ("", *(o for _f, o in walk_folders if o is not None and "$" not in o and "`" not in o)):
                if seed not in starts:
                    walk_folders.append((seed, None))
                    starts.append(seed)
        (cwd, oldpwd), maybe = walk_folders[0], [(f, o, None) for f, o in walk_folders[1:]]
        seen = [f for f, _o in walk_folders]
    previous: str | None = None
    position = 0
    open_args: list[tuple[str, str] | None] = []  # per open `(`, the command whose arguments it stands among
    segments = _segments_with_ops(command)
    roles = _case_roles(segments)  # the segments that are case pattern lists
    arith_depth, in_test = 0, False
    # Where a segment surely runs when its body does: not in a subshell, an if/case branch or a loop, nor after
    # `&&`/`||`, nor in a pipeline but its last element (_record_command_words' `certain`).
    paren_depth, compound = 0, 0
    brace_depth = 0  # `{ … }` groups, so a pipeline into one doesn't end at its `;`
    piped_at: tuple[int, int] | None = None  # the paren and brace depths of the pipe this segment's pipeline has
    # The stdin of each pipeline member still open, innermost last: what is piped into it, the `{ …; }` or `( … )`
    # piped in whole (fed_group), and the (paren, compound, brace) depths of its pipe. Every command in a member that
    # is a subshell, a group, an if/while/for/until or case reads that stdin unless piped into itself
    # (`printf 'cat x' | (true; sh)`, `| while read l; do sh; done`), as does a walk's whole text given ``stdin``.
    member_stdin: list[tuple[str, str | None, tuple[int, int, int]]] = (
        [] if walk_stdin is None else [(walk_stdin, None, (-1, -1, -1))]
    )
    # The bodies of the functions this command defines (see _function_spans): walked as definitions, where `$1` is
    # the arguments of calls judged on their own, and whose assignments are the body's, not the command's.
    function_bodies = _function_spans(command)
    outer_defining = _STATE["defining"]
    in_body: tuple[int, int, str | None] | None = None
    saved_words: dict[str, tuple[str, list[str]]] | None = None
    for k, (segment, op) in enumerate(segments):
        position += len(op)
        here, position = position, position + len(segment)
        scripts = [body for at_, body in readable if here <= at_ < position]  # this segment's `<(…)`, `=(…)`
        # Those it takes as input (`f < <(…)`, `f 3< <(…)`, `<> =(…)`), each now `< /dev/fd/63` in the command.
        inputs = [
            body for at_, body in readable if here <= at_ < position and re.search(r"<>?[ \t]*$", command[here:at_])
        ]
        # A case pattern list's `(`, `|` and `)` (_case_roles) are no subshell and no pipe: as syntax, no operator.
        syntax = "" if roles.neutral[k] else op
        fed = previous if syntax in ("|", "|&") else None  # the segment piped into this one
        # The `{ …; }` or `( … )` piped into it whole (`fed` is only its last segment): _sender_stdin_read's.
        _STATE["fed_group"] = _group_before(command[: here - len(op)]) if fed is not None else None
        pipe_depths = (paren_depth, compound, brace_depth)
        if syntax in ("|", "|&"):
            piped_at = (paren_depth, brace_depth)  # in a later member of a pipeline, whose commands run at once
        elif op in (";", "\n", "&&", "||") and piped_at is not None:
            if paren_depth <= piped_at[0] and brace_depth <= piped_at[1]:
                piped_at = None  # the pipeline ended: what follows runs after it
        _links_passed(op, command, paren_depth, brace_depth)
        may_race = _links_may_race()
        next_op = "" if k + 1 >= len(segments) or roles.neutral[k + 1] else segments[k + 1][1]
        inside = next((span for span in function_bodies if here < span[1] and position > span[0]), None)
        if inside != in_body:
            if saved_words is not None:
                _leave_body(saved_words, None)
            saved_words = _enter_body(depth) if inside is not None and inside[2] else None
            in_body = inside
        _STATE["defining"] = outer_defining or (inside[2] if inside is not None else False)
        paren_depth += (syntax == "(") - (syntax == ")")
        # Where a word is no program: a `case` pattern list (`*.md|*.txt)`), arithmetic (`(( ($n + 1) * 2 ))`,
        # `$(( $n + 1 ))`), a `[[ … ]]` test's operands (split at its `||`), an array's words (`arr=("$@")`), and a
        # short-form loop's word list (`foreach x (…)`). A test ends with its simple command.
        if op in (";", "\n", "&"):
            in_test = False
        if arith_depth:
            arith_depth += (op == "(") - (op == ")")
        elif op == "(" and k > 0 and segments[k - 1] == ("", "("):
            arith_depth = 2
        test = in_test
        items = op == "(" and k > 0 and segments[k - 1][0].rstrip().endswith("=")
        word_list = op == "(" and k > 0 and _opens_word_list(_mask_quoted(segments[k - 1][0]))
        # A reserved word before a group is still that group (`time { …; }`, `nocorrect { …; }`: re-review of
        # #876): without it the `;` inside reads as the pipeline's end. Words that are no command's (a pattern,
        # a test's or arithmetic's operand, a list's item) open and close nothing, though they spell `esac`,
        # `fi`, `done` or `}`: `case x in (esac) …`, `[[ x || fi ]]`, `(( 1 || done ))`, `foreach x (done) …`.
        if roles.pattern[k] or test or arith_depth > 0 or items or word_list:
            leading = []
        elif roles.brace_close[k]:
            leading = ["esac"]  # zsh's `case x { … }` closes with a `}`, its own and no group's
        else:
            leading = [
                w
                for w in itertools.takewhile(lambda w: w in _COMPOUND_WORDS or w in _PRECOMMAND_WORDS, segment.split())
                if w not in _PRECOMMAND_WORDS
            ]
        compound = max(0, compound + sum(w in _OPENERS for w in leading) - sum(w in _CLOSERS for w in leading))
        brace_depth = max(0, brace_depth + leading.count("{") - leading.count("}"))
        depths_now = (paren_depth, compound, brace_depth)
        # A member ends where its depths fall back to its pipe's: a `)` back at them ends no member, though
        # (`| () ( sh )`, `| foreach x (1) sh; end`: an anonymous function's or a list's parentheses), the next
        # separator does.
        while (
            member_stdin
            and not any(a > b for a, b in zip(depths_now, member_stdin[-1][2], strict=True))
            and not (syntax == ")" and depths_now == member_stdin[-1][2])
        ):
            member_stdin.pop()  # the member closed (`)`, `}`, `done`, `fi`, `end`), or the pipeline ended
        if fed is not None:
            member_stdin.append((fed, _STATE["fed_group"], pipe_depths))
        elif member_stdin:
            fed, _STATE["fed_group"] = member_stdin[-1][0], member_stdin[-1][1]
        if op in (";", "\n", "||", "&"):
            here_depth = (paren_depth, compound, brace_depth)
            maybe = [
                (c, o, None if w is not None and all(a <= b for a, b in zip(here_depth, w, strict=True)) else w)
                for c, o, w in maybe
            ]
        _STATE["seg_stack"] = stack  # for the code this segment runs in the same shell (_seg_folders)
        judge_bodies(position, fed, segment)
        # The here-documents this command takes run their substitutions now, with the variables set so far.
        results += [(here, found) for found in _expanding_bodies(segment, depth)]
        unparsed, _STATE["unparsed"], _STATE["parsing"] = _STATE["unparsed"], False, True
        clean, targets, reads, strings = _redirects(segment)
        words = _tokens(clean)
        _STATE["parsing"] = False
        # A segment that doesn't parse is the gate's misreading (a real unclosed quote is a syntax error, and nothing
        # runs): it fails closed only where it may hide a read (a reading command or an input redirect).
        _STATE["unparsed"] = unparsed or (_STATE["unparsed"] and _reads_something(words, reads))
        _record_vars(words, [*targets, *reads, *strings])
        # The same words, with what their quotes keep literal marked so (see _SHIELD): a quoted regex
        # (`grep -o "a/(b|c)[^/]*/…"`) is no glob for the read checks, and a quoted `rea?` no glob as a program.
        literal_words, literal_reads = words, reads
        shielded = _shield_quoted(segment)
        if shielded != segment:
            kb_clean, _writes, literal_reads, _strings = _redirects(shielded)
            literal_words = _tokens(kb_clean)
        escaped = _shield_escaped(shielded)
        word_literals = literal_words if escaped == shielded else _tokens(_redirects(escaped)[0])
        marked = _mark_operators(escaped) if _STATE["extended_glob"] else escaped
        globbed = word_literals if marked == escaped else _tokens(_redirects(marked)[0])
        if _STATE["null_glob"] and len(globbed) == len(words):  # a glob that matches nothing goes, as `x(N)`
            _STATE["gone_words"].update(
                w for w, lit in zip(words, globbed, strict=True) if _globs(_EDITED.sub("$_", lit))
            )
        _note_quoting(segment, words)
        # `case`, `esac` and `[[` count only as the keyword itself, bare in the text (`"case"` is a program's name).
        head = _raw_head(segment)
        pattern = roles.pattern[k] or roles.brace_close[k] or head == "esac"
        if head == "[[":
            in_test = "]]" not in words  # the words without their redirects: `]]>/dev/null` ends it too
        elif in_test and "]]" in words:
            in_test = False
        if items and next_op == ")":
            _record_array(segments[k - 1][0], words)  # `cmd=(git status)`: "${cmd[@]}" is those words
        skip = pattern or arith or arith_depth > 0 or test or items or _STATE["literals"] > 0
        variants = [(words, globbed)] if skip else _command_word_variants(words, globbed)
        shifted: list[tuple[list[str], list[str]]] = []
        if not skip and not isinstance(variants, str):
            # Judged with its command words filled in (`=env`, `$E`): which word is the program depends on the locale,
            # on a rewrite, or on env, or the shell builds an option that names one (rounds 20 to 23 of #1036). So is
            # what a runner in it runs, however the shell reads the runner's own words (`nice -n $X 5 cat n`).
            variants, unplaced = _options_put(variants)
            moved_words = _shifted_variants(variants, segment, depth)
            if isinstance(moved_words, str):
                variants = moved_words
            else:
                shifted, hidden = _options_put(moved_words)
                unplaced = unplaced or hidden
            _STATE["unparsed"] = _STATE["unparsed"] or unplaced
        if not isinstance(variants, str):  # the read checks keep the words as before where none was filled in
            variants = [(w, literal_words if lit is globbed else _unmark_operators(lit)) for w, lit in variants]
            shifted = [(w, _unmark_operators(lit)) for w, lit in shifted]
        array = bool(words) and next_op == "(" and words[-1].endswith("=")  # `c=(read HOME)`
        certain = (
            op in ("", ";", "\n", ")")
            and next_op not in ("|", "|&")
            and paren_depth <= 0
            and compound == 0
            and bool(_STATE["body_depths"])
            and _STATE["body_depths"][-1] == depth
        )
        _record_command_words(words, array, certain)
        if (
            depth == 0
            and op in ("", ";", "\n")
            and next_op not in ("|", "|&", "&")
            and paren_depth <= 0
            and compound == 0
            and brace_depth == 0
            and inside is None
            and not re.search("[<>]", _mask_quoted(segment))  # `X=5 </nosuch`: a redirect that fails sets nothing
        ):  # `X=5` as a command that surely runs, in this shell: $X is no missing word after it (_shifted_variants)
            _STATE["sure"].update((name, _STATE["words"].get(name)) for name in _assigned_names(words))
        found = variants if isinstance(variants, str) else None
        resolved = words
        as_written = 0 if isinstance(variants, str) else len(variants)
        for n_, (words_, literal_) in enumerate([] if isinstance(variants, str) else [*variants, *shifted]):
            if _KB_READ is not None:
                _record_listed_reads(words_, fed)
            _STATE["no_program"] = skip  # its first word names no program: no UNMODELLED operands (_kb_read)
            found = _segment_escape(
                words_, literal_, segment, targets, literal_reads, strings, fed, cwd, oldpwd, depth, next_op,
                procsubs=scripts, inputs=inputs,
            )  # fmt: skip
            _STATE["no_program"] = False
            if found is None and not skip and _KB_READ is not None:
                found = _path_word_form(words_)
            if words_ is not words:
                _record_hashed(
                    words_, segment
                )  # `H=hash; $H s=/x`, `for c in hash; do $c s=/x`: as the walk filled it in
            if resolved is words and words_ is not words and n_ < as_written:
                resolved = words_
            if found is not None:
                break
        # zsh's `{ a } always { b }` and `for i (1 2) cmd` hold a second command in the same words: each is judged.
        for j in [] if found is not None or skip else _inner_starts(words):
            inner = _command_word_variants(words[j:], word_literals[j:])
            if isinstance(inner, str):
                found = inner
                break
            wider = _shifted_variants(inner, segment, depth)
            if isinstance(wider, str):
                found = wider
                break
            for words_, literal_ in [*inner, *wider]:
                literal_ = literal_words[j:] if literal_ == word_literals[j:] else literal_
                found = _segment_escape(
                    words_, literal_, segment, targets, literal_reads, strings, fed, cwd, oldpwd, depth, next_op,
                    procsubs=scripts, inputs=inputs,
                )  # fmt: skip
                if found is None and _KB_READ is not None:
                    found = _path_word_form(words_)
                if found is not None:
                    break
            if found is not None:
                break
        # The same segment from each other folder the shell may be in (a `cd` before it may have been refused).
        others = [(c, o) for c, o, w in maybe if w is None and (c, o) != (cwd, oldpwd)]
        if found is None and not isinstance(variants, str):
            for other_cwd, other_old in others:
                for words_, literal_ in [*variants, *shifted]:
                    found = _segment_escape(
                        words_, literal_, segment, targets, literal_reads, strings, fed, other_cwd, other_old, depth,
                        next_op, procsubs=scripts, inputs=inputs,
                    )  # fmt: skip
                    if found is not None:
                        break
                if found is not None:
                    break
        if found is None:
            found = _links_race(words, may_race)
        if not _makes_no_link(words):
            _STATE["link_maker_ran"] = True
        _after_segment(words, segment)
        if op == ")" and open_args:
            opener = open_args.pop()
            if opener is not None:  # `typeset q=(1) "y="$a`: arguments still, of the command before the `(`
                _record_hashed([opener[0], *words], f"{opener[1]} {segment}")
        else:
            opener = None
        if next_op == "(":
            open_args.append(opener or _argument_head(resolved, segment))
        if not isinstance(variants, str) and any(_sources_file(w) for w, _ in variants):
            _after_segment([".", *words[1:]])  # `S=.; $S ./f`: the command word, filled in, sources a file
        if _KB_READ is not None:
            _planted_done(depth)
        grown = len(_STATE["made_links"]) + len(_STATE["opaque_trees"])
        _record_made_links(resolved, cwd, word_literals if resolved is words else None)
        for words_, _literal in shifted:
            _record_made_links(words_, cwd)
        if piped_at is not None and len(_STATE["made_links"]) + len(_STATE["opaque_trees"]) > grown:
            # A link or extract in a later member of a pipeline may run before a write in an earlier one; one in
            # its first member, or a pipeline after it (`tar -C q 2>&1 | tail`), runs in the text's order.
            _STATE["reorders"] = True
        if found == "env":
            return "env"
        results.append((here, found))
        if _KB_READ is not None:
            for words_ in [words, *(w for w, _literal in shifted)]:
                _STATE["links"].extend(_link_targets(words_, cwd))
                change = _changes_folders(words_)
                if change and _STATE["fs_changed"] != "vault-copy":
                    _STATE["fs_changed"] = change
        previous = segment if resolved is words else _resolved_text(segment, words, resolved)
        if resolved is not words:  # for the gate's text check too (raw_read), in the folder it runs in
            RESOLVED.append(f"cd {shlex.quote(cwd)} && {previous}" if cwd else previous)
        if shifted:
            for text in dict.fromkeys(runner_words.as_text(w, lit) for w, lit in shifted):
                for where_ in dict.fromkeys([cwd, *(c for c, _o in others)]):
                    RESOLVED.append(f"cd {shlex.quote(where_)} && {text}" if where_ else text)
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
                for words_ in [words, *(w for w, _literal in shifted)]:
                    _record_removed(words_, where_)  # wherever it may run: what it may remove may be gone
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
                maybe = [(c, oldpwd, w) for c, _o, w in maybe]
        bare = words
        while bare and _ASSIGN.match(bare[0]):
            bare = bare[1:]
        if bare[:1] in (["cd"], ["pushd"], ["chdir"], ["popd"]):
            wait = (paren_depth, compound, brace_depth) if next_op == "&&" else None
            landed, stays = _cd_folders(bare, cwd, oldpwd, seen, stack)
            # `CDPATH=.. cd .` looks for `.` in `..` first: where it lands is unknown (review of #855, round 4). So
            # after `CDPATH=…`, `cdpath=(…)` or `export CDPATH` anywhere in the command (review of #1046).
            if _STATE["cdpath_set"] or any(w.startswith("CDPATH=") for w in words[: len(words) - len(bare)]):
                landed, stays = UNPLACED_CWD, [landed, *stays]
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
            elif bare[0] == "pushd" and len(bare) == 1 and stack:
                stack[-1] = cwd  # a swap: the folder it left takes the top's place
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
        elif _cd_unseen(segment, bare, fed, bool(scripts)):
            # A `cd` the walk doesn't follow: in a group, a branch or a loop, in eval's text or a function's body,
            # behind a precommand or `builtin` (`{ cd -; }`, `eval 'cd ~-'`, `f(){ cd x; }; f`, `time cd -`). From
            # here the shell may be in any folder, the one it was in among them (review of #1046, B2).
            if cwd not in seen:
                seen.append(cwd)
            kept = [(c, o, w) for c, o, w in [(cwd, oldpwd, None), *maybe] if c != UNPLACED_CWD]
            cwd, oldpwd, stack = UNPLACED_CWD, None, []
            maybe = list({(c, o): (c, o, w) for c, o, w in reversed(kept)}.values())[::-1][:MAX_FOLDERS]
    if saved_words is not None:
        _leave_body(saved_words, None)
    _STATE["defining"] = outer_defining
    judge_bodies(len(command) + 1)
    for number in own:  # a body no segment named (the walk misread its command): judged as before, at the end
        results += [(len(command), found) for found in _expanding_bodies(f"__scout_hd_{number}__", depth)]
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
        if _STATE["defining"] or _STATE["named"]:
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
    words: list[str], literal_words: list[str], reads: list[str], targets: list[str], cwd: str, oldpwd: str | None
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
    from scout.kb.hook_paths import UNRESOLVED

    guesses = ("detach", "git <unknown>", *((UNRESOLVED, EVAL_TEXT_FORM) if _STATE["named"] else ()))
    for program in _GUARDED:
        guessed = [*words[:at], program, *words[at + 1 :]]
        found = _words_escape(guessed, 0) or _hook_write_form(guessed, targets, cwd, guess=True)
        # A guess's subcommand being a variable (`$p "$@"` as `git "$@"`) says nothing: only what it spells counts.
        if found is not None and found not in guesses:
            return found
    if _PROTECT is not None:
        for word in operands:
            for value in _substitute(word):
                if value and not value.startswith("-") and "$" not in value and "`" not in value:
                    found = _check(value, True, cwd)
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
    procsubs: list[str] | None = None,
    inputs: list[str] | None = None,
) -> str | None:
    """One segment's verdict, its command words filled in (see :func:`_command_word_variants`): its writes and
    escapes as written, then its reads once for each way the shell may build an interpreter's program in it
    (:func:`_program_fillings`). ``procsubs``: the commands of its ``<(…)`` and ``=(…)``, in order, for one given
    as a script (:func:`_procsub_script_escape`), judged first; ``inputs``: those of them it takes as input
    (``f < <(…)``), which the code it runs reads (:func:`_segment_input`)."""
    found = _procsub_script_escape(words, literal_reads, procsubs or [], cwd, depth)
    if found is not None:
        return found
    found = _segment_checks(words, literal_words, segment, targets, literal_reads, strings, fed, cwd, oldpwd, depth,
                            next_op, inputs)  # fmt: skip
    if found is not None or (_SECRET is None and _KB_READ is None) or _UNKNOWN_READER in words:
        return found
    bodies: list[tuple[str, bool]] = _STATE["bodies"]
    for words_, literal_, strings_, shielded, fed_, filled in _program_fillings(
        words, literal_words, segment, strings, fed, cwd
    ):
        saved = {i: bodies[i] for i in filled}
        for i, text in filled.items():
            bodies[i] = (text, bodies[i][1])
        _STATE["filled_strings"] = shielded
        try:
            if filled or words_ is not words or strings_ is not strings or fed_ != fed:
                # The program as it runs, through the escape and write checks too (`f=urlopen; …u.$f(…)`); the
                # command as written went first, so its verdict keeps its own form.
                found = _segment_checks(
                    words_,
                    literal_,
                    segment,
                    targets,
                    literal_reads,
                    strings_,
                    fed_,
                    cwd,
                    oldpwd,
                    depth,
                    next_op,
                    inputs,
                )
                if found is not None:
                    return found
            found = _segment_reads(
                words_, literal_, segment, targets, literal_reads, strings_, fed_, cwd, oldpwd, depth
            )
        finally:
            _STATE["filled_strings"] = None
            for i, kept in saved.items():
                bodies[i] = kept
        if found is not None:
            return found
    return None


def _segment_input(segment: str, strings: list[str], fed: str | None, inputs: list[str] | None = None) -> str | None:
    """What the code a segment runs reads on its stdin, as a command that prints it: the segment's here-strings
    and here-documents (``f <<< 'cat x'``, ``sh -c sh <<EOF``), with what ``echo`` or ``printf`` piped in prints
    (zsh's MULTIOS hands a command every input it is given), all as one ``printf``; else ``fed``, the segment
    piped in. A here-document whose body the shell expands keeps its ``$`` (it stays unknown to the walk).
    ``inputs``, the commands of the process substitutions it takes as input (``f < <(printf 'cat x')``, on any
    descriptor as a here-string is), print theirs: alone, the command itself; with anything else, one ``{ …; }``
    group of them all (:func:`_one_writer`), which the pipe rules can't read."""
    bodies: list[tuple[str, bool]] = _STATE["bodies"]
    texts = [_arg_text(s) for s in strings]
    for m in _HD_MARK.finditer(segment):
        k = int(m[1])
        if k < len(bodies):
            body, expands = bodies[k]
            texts.append(_arg_text(body) if expands else shlex.quote(body))
    if inputs:
        printed = ["printf '%s\\n' " + " ".join(texts)] if texts else []
        return _one_writer([*([fed] if fed else []), *inputs, *printed])
    if not texts:
        return fed
    texts = [*(shlex.quote(t) for t in _fed_texts(fed)), *texts]
    return "printf '%s\\n' " + " ".join(texts)


def _segment_checks(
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
    inputs: list[str] | None = None,
) -> str | None:
    """:func:`_segment_escape`'s write and escape checks."""
    # The code it runs reads its stdin and starts in its folder: a function's body, `sh -c`'s script, `env sh`.
    seg_stdin = _segment_input(segment, strings, fed, inputs)
    _STATE["seg_stdin"], _STATE["seg_cwd"], _STATE["seg_oldpwd"] = seg_stdin, cwd, oldpwd
    if _UNKNOWN_READER in words:
        return _hook_write_form(words, targets, cwd, fed) or _unknown_reader_escape(
            words, literal_words, literal_reads, targets, cwd, oldpwd
        )
    found = _words_escape(words, depth)
    if found in (None, "detach"):
        # A protected write, or a command ssh runs (its ProxyCommand), says more than that it detaches: a caller
        # that runs it as a command (`rsync -e 'ssh …'`) lets "detach" by (B5 of #855's review).
        found = _hook_write_form(words, targets, cwd, fed) or _ssh_escape(words, cwd, depth) or found
    if found is None:
        found = _wrapped_escape(words, cwd, fed, depth)
    if found is None and next_op != "(":  # `f()` defines f
        for i in _command_word_indexes(words):
            if words[i] in _STATE["functions"]:
                found = _call_escape(words[i], words[i + 1 :], depth, cwd)
                if found is not None:
                    return found
    if found is None and _PROTECT is not None:
        for program in _interpreter_programs(words, segment, strings, fed) or []:
            found = _program_escape(program, cwd, depth, _program_argv(words, program))
            if found is not None:
                break
    lead = words  # past assignments and keywords (`{ . "$1"; }`), as _shell_stdin_program reads them
    while lead and (_ASSIGN.match(lead[0]) or lead[0] in _KEYWORDS or _program(lead[0]) in _PREFIX):
        lead = lead[1:]
    if found is None and _PROTECT is not None and lead[:1] in (["source"], ["."]) and len(lead) > 1:
        operand = lead[2] if lead[1] == "--" and len(lead) > 2 else lead[1]
        if _positional_word(operand):
            from scout.kb.hook_paths import UNRESOLVED

            return UNRESOLVED  # `f() { . "$1"; }; f /dev/stdin <<< …`: a script a call names, maybe its stdin
    if found is None and _shell_stdin_program(words):
        found = _shell_stdin_escape(segment, strings, fed, depth, _stdin_args(words), cwd)
    return found


def _segment_reads(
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
) -> str | None:
    """:func:`_segment_escape`'s read checks, for one filling of an interpreter's program."""
    found: str | None = _secret_read(literal_words, literal_reads, cwd)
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
    if found is None and _KB_READ is not None:
        found = _file_runner_form(literal_words, cwd, depth, segment)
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
        # The GH_CONFIG_DIR the command runs with, from every word in front of it (_chain_gh_config): the only
        # variable carried in, for _gh_form. A command that isn't the tail of the words (find's `{}`) gets none.
        tail = words[len(words) - len(command) :] == command
        gh_config = _chain_gh_config(words[: len(words) - len(command)], None) if tail else None
        program = shlex.join(command if gh_config is None else [f"GH_CONFIG_DIR={gh_config}", *command])
        name = _program(command[0])
        scripts = _bound_script(command[1:], name) if name in _SHELLS else None
        if scripts is None and name == "eval":
            scripts = [" ".join(command[1:])]
        programs = [program]
        if scripts is not None and folder:
            programs = scripts  # a nested shell's script starts in the folder it was given, not the walk's ""
        # It reads the segment's stdin (`printf 'cat x' | timeout 5 sh`), but for what xargs and parallel run. A
        # shell or eval reads the segment's own here-string as that stdin (`env bash stdin <<< …`); any other program
        # the pipe, as before (`timeout 120 python3 - <<'EOF'`'s body is judged as the segment's own).
        runners = words[i : len(words) - len(command)] if tail else words[i:]
        own = name in _SHELLS or name == "eval"
        stdin = (
            None if any(_program(w) in ("xargs", "parallel") for w in runners) else _STATE["seg_stdin"] if own else fed
        )
        if scripts is not None and name in _SHELLS:  # a child shell: its own $OLDPWD (_child_folders)
            inner = _merge([_child_escape(p, depth + 1, folder, stdin=stdin) for p in programs])
        elif "$" in folder or "`" in folder:  # a folder the gate can't place: given, not a quoted `cd` (_run_escape)
            inner = _run_escape(programs[0], depth + 1, stdin=stdin, folders=[(folder, _STATE["seg_oldpwd"])])
        else:
            moved = f"cd {shlex.quote(folder)} && {programs[0]}" if folder else programs[0]
            inner = _run_escape(moved, depth + 1, stdin=stdin)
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


# A script named by a file descriptor: what `<(…)` and `=(…)` become (/dev/fd/63), or one spelt out. fd 0 is stdin.
# Matched in a word with its slashes and `.` steps folded (_fd_normal): `/dev/fd//3`, `/dev/./fd/3`.
_FD_SCRIPT = re.compile(r"/dev/fd/(?!0+$)[0-9]+|/proc/(?:self|[0-9]+)/fd/(?!0+$)[0-9]+")
# The startup files a shell runs before its program: bash's `--rcfile`/`--init-file` (an interactive shell's), and
# what `BASH_ENV` (bash's, non-interactive) and `ENV` (sh's and dash's, interactive) name.
_STARTUP_FILES = ("--rcfile", "--init-file")
# Python's options that take no value; `-W` and `-X` take one (the rest of the word, else the next), `-c` ends the
# options with a program and `-m` with a module.
_PY_NO_VALUE = frozenset("bBdEhiIOPqRsSuvVx?")
# Modules that run a script named in what follows, after options of their own (`-m cProfile -o out x.py`,
# `-m trace --count x.py`): what they run can't be placed among their words.
_SCRIPT_MODULES = frozenset({
    "cProfile", "profile", "trace", "pdb", "runpy", "doctest", "pytest", "unittest", "coverage", "IPython", "ipdb",
    "pudb", "pyinstrument", "scalene", "viztracer", "kernprof", "line_profiler", "memory_profiler",
})  # fmt: skip
# Each other interpreter's inline-program options (they take the next word), and the option words it takes that
# change nothing about where its script is (`perl -n`, `ruby -w`). Any other option is one the gate doesn't model.
_INLINE_FLAGS = {
    "perl": ("-e", "-E"), "ruby": ("-e",), "node": ("-e", "-p", "--eval", "--print"),
    "bun": ("-e", "-p", "--eval", "--print"), "php": ("-r",),
}  # fmt: skip
_SAFE_FLAGS = {
    "perl": re.compile(r"-[nplawsWtTUuXc]+[0-9]*|-0[0-7]*|-[iF]\S*"),
    "ruby": re.compile(r"-[nplawsvdc]+|-W[0-2]?"),
    "node": re.compile(r"--(?:no-warnings|no-deprecation|trace-warnings|enable-source-maps)"),
    "bun": re.compile(r"--(?:silent|bun)"),
    "php": re.compile(r"-[nqH]+"),
}  # fmt: skip
# The options of theirs that take a value, the next word or the rest of their own (`ruby -Ilib`, `node
# --require=mod`), and change nothing about where the script is.
_INTERP_VALUES = {
    "ruby": ("-I", "-r", "-C", "-E", "--encoding"),
    "node": ("-r", "--require", "--import", "--loader", "--experimental-loader", "--title"),
    "perl": ("-I", "-M", "-m"),
}  # fmt: skip


def _fd_normal(word: str) -> str:
    """``word`` with runs of ``/`` made one and ``/./`` and ``x/../`` steps taken, as the kernel reads a path:
    ``/dev/fd//3`` and ``/dev/./fd/3`` are ``/dev/fd/3``. For the device checks it is all used for, a path under
    ``/dev`` or ``/proc`` in any letter case is lowercased (APFS ignores case: ``/DEV/stdin``), and once its steps
    are taken, every ``/System/Volumes/Data`` (the data volume, firmlinked to ``/``) and ``/Volumes/<name>`` that
    links to ``/`` (the boot volume's: ``/Volumes/Macintosh HD/dev/stdin``) in front is taken off (review of #1046)."""
    word = _fd_steps(re.sub(r"/+", "/", word))
    while True:
        front = _DATA_VOLUME.match(word) or _VOLUME.match(word)
        if front is None or (front.re is _VOLUME and os.path.realpath(front[0]) != "/"):
            return _fd_folded(word)
        word = word[front.end() :] or "/"


def _fd_steps(word: str) -> str:
    """``word`` with its ``/./`` and ``x/../`` steps taken (:func:`_fd_normal`)."""
    while True:
        # (a step down then up, never two steps up: `/a/../..` is `/..`, not `/a`)
        folded = re.sub(r"/(?!\.\.(?:/|$))[^/]+/\.\.(?=/|$)", "", re.sub(r"/\.(?=/|$)", "", word))
        folded = re.sub(r"^/\.\.(?=/|$)", "", folded) or ("/" if word.startswith("/") else "")  # the root's parent
        if folded == word:
            return word
        word = folded


# The data volume's folder, firmlinked to / (`/System/Volumes/Data/Volumes` is `/Volumes`).
_DATA_VOLUME = re.compile(r"/system/volumes/data(?=/|$)", re.IGNORECASE)
# A volume's folder under /Volumes, which may be a link to / (the boot volume).
_VOLUME = re.compile(r"/volumes/[^/]+(?=/|$)", re.IGNORECASE)


def _fd_folded(path: str) -> str:
    """``path`` lowercased when it is under ``/dev`` or ``/proc`` in any letter case (APFS ignores case)."""
    return path.lower() if re.match(r"/(?:dev|proc)(?:/|$)", path, re.IGNORECASE) else path


def _may_glob_device(word: str) -> bool:
    """Whether ``word``, a glob or brace word, may name a path under ``/dev`` or ``/proc`` once expanded, stdin
    or another fd: ``/dev/std?n``, ``/de?/stdin``, ``/dev/**/stdin``, ``/dev/fd/[3]``, ``/dev/{stdin,}``. A
    script the gate can't read. Its first folder is matched on its own, so ``*`` and ``*/*`` aren't one. Each
    expansion is placed first (:func:`_script_places`): ``../../dev/std?n``, ``*/stdin`` from ``/``, ``std?n``
    from ``/dev``, and from a folder the gate can't place, a glob that may match a descriptor's name under it."""
    if not re.search(r"[*?\[{]", word):
        return False
    from scout.kb import raw_read

    for each in raw_read.brace_expand(word) or [_brace_superset(word)]:
        known, guessed = _script_places(each)
        for path in (_fd_normal(each), known or ""):
            first = path.split("/")[1].lower() if path.startswith("/") else ""  # `/DE?/stdin`: APFS ignores case
            if first and any(fnmatch.fnmatchcase(top, first) for top in ("dev", "proc")):
                return True
        if any(fnmatch.fnmatchcase(sample, g.lower()) for g in guessed for sample in _DEVICE_SAMPLES):
            return True
    return False


def _stdin_path(path: str) -> bool:
    return path in _STDIN_FILES or re.fullmatch(r"/dev/fd/0+|/proc/(?:self|[0-9]+)/fd/0+", path) is not None


def _stdin_named(word: str) -> bool:
    """Whether a script word names stdin: ``-``, ``/dev/stdin``, ``/dev/fd/0``, ``/proc/self/fd/0``, however it
    gets there (:func:`_script_places`): ``stdin`` from ``/dev``, ``0`` from ``/dev/fd``, ``../../dev/stdin``,
    ``~/../../dev/stdin``, ``"$TMPDIR/../../dev/stdin"``, ``~-/stdin`` after ``cd /dev; cd -``."""
    if _stdin_path(_fd_normal(word)):
        return True
    known, guessed = _script_places(word)
    return (known is not None and _stdin_path(known)) or any(map(_stdin_path, guessed))


def _fd_placed(word: str) -> bool:
    """Whether a script word placed (:func:`_script_places`) somewhere other than it is spelt names a file
    descriptor other than stdin: ``3`` from ``/dev/fd``, ``../../dev/fd/3``, ``3`` from a folder the gate can't
    place. Its text is one the gate can't see."""
    known, guessed = _script_places(word)
    placed = known is not None and known != _fd_normal(word) and _FD_DEVICE.fullmatch(known) is not None
    return placed or any(_FD_DEVICE.fullmatch(g) for g in guessed)


# Under each of these a folder the gate can't place may be: what a script word names past it may be stdin or another
# descriptor (`stdin` from /dev, `0` from /dev/fd, `dev/stdin` from /, `fd/0` from /proc/self).
_DEVICE_BASES = ("/", "/dev/", "/dev/fd/", "/proc/self/", "/proc/self/fd/")
# A file descriptor's path: stdin's, or another the shell opened (`3<<<`, a process substitution's).
_FD_DEVICE = re.compile(r"/dev/(?:stdin|fd/[0-9]+)|/proc/(?:self|[0-9]+)/fd/[0-9]+")
# What a glob under _DEVICE_BASES is matched against: stdin's names and a few descriptors' (`/dev/fd/[3]`, `*/stdin`).
_DEVICE_SAMPLES = ("/dev/stdin", "/dev/fd/0", "/dev/fd/3", "/dev/fd/63", "/proc/self/fd/0", "/proc/self/fd/3")


def _script_places(word: str) -> tuple[str | None, list[str]]:
    """Where a script word leads, for the stdin and descriptor checks: the absolute path, its ``/``, ``.`` and
    ``..`` steps folded (:func:`_fd_normal`), when the gate can place it; else the paths it may be under each of
    :data:`_DEVICE_BASES`. A relative word is read from the folder the segment runs in (``cd /dev && bash
    stdin``), ``~`` from the run's HOME, ``~+``/``$PWD`` and ``~-``/``$OLDPWD`` from the folders the gate
    tracks. Past a part it can't work out (another variable, ``~user``, a substitution, a folder it can't place)
    the word may be anywhere: what follows that part, its leading ``..`` steps taken off (``"$TMPDIR/../../dev/
    stdin"`` climbs to ``/`` from any folder deep enough), goes under each base. ``(None, [])`` for ``-``, an
    empty word and one with nothing past such a part."""
    if word in ("", "-"):
        return None, []
    cwd, oldpwd = _STATE["seg_cwd"], _STATE["seg_oldpwd"]
    home = _STATE.get("home")
    m = re.match(r"(~[+-]?|\$\{(?:PWD|OLDPWD|HOME)\}|\$(?:PWD|OLDPWD|HOME)(?!\w))(?=/|$)", word)
    if m is not None:
        name = m[1].strip("${}")
        if name in ("~", "HOME"):
            base: str | None = home
        else:
            base = _folder_path(cwd if name in ("~+", "PWD") else oldpwd)
        path = f"{base if base is not None else SUBST}{word[m.end() :]}"
    elif word.startswith("/"):
        path = word
    elif re.match(r"[$`~]", word):
        path = f"{SUBST}/{word}"
    else:
        base = _folder_path(cwd)
        path = f"{base if base is not None else SUBST}/{word}"
    parts = path.split("/")
    unknown = [
        i for i, part in enumerate(parts)
        if re.search(r"[$`]", part) or part.startswith("~") or any(c in part for c in _MARKS)
    ]  # fmt: skip
    if not unknown:
        return _fd_normal(path), []
    tail = _fd_normal("/" + "/".join(parts[unknown[-1] + 1 :])).lstrip("/")
    return None, ([_fd_normal(b + tail) for b in _DEVICE_BASES] if tail else [])


# The gate's own marks in a folder (a find's match, its folder, its name): a place it puts in later.
_MARKS = (MATCH, MATCH_FOLDER, MATCH_NAME)


def _folder_path(folder: str | None) -> str | None:
    """A folder as :func:`_run_escape_walk` keeps it ("" the session's, ``docs/`` relative to it), as an absolute
    path, or None when the gate can't place it (an expansion, a find's match, an unknown ``$OLDPWD``)."""
    if folder is None or re.search(r"[$`]", folder) or any(c in folder for c in _MARKS):
        return None
    home = _STATE.get("home")
    if folder.startswith("~"):
        return home.rstrip("/") + folder[1:] if home and re.match(r"~(?:/|$)", folder) else None
    if folder.startswith("/"):
        return folder.rstrip("/") or "/"
    session = _STATE.get("session_cwd")
    return posixpath.join(session, folder).rstrip("/") if session else None


def _interpreter_operands(interpreter: str, args: list[str]) -> tuple[int | None, int | None]:
    """How an interpreter reads ``args``: where its script is (``len(args)`` when it reads its program from stdin,
    None when it runs an inline program or a module), and where the words the gate doesn't model start (None when
    it models them all). Python's options are modelled whole; another interpreter's only as far as its inline
    programs and :data:`_SAFE_FLAGS` go. Past an option it doesn't model, any word may be a script it runs (`ruby
    -E UTF-8 x.rb`, `node --title t x.js`, `php -d x=y x.php`), so a caller judges each from there as one."""
    n = len(args)
    if interpreter == "deno":
        if args[:1] == ["eval"]:
            return None, None
        if args[:1] == ["run"] and (n == 1 or not args[1].startswith("-")):
            return (2, None) if n > 1 and args[1] == "--" else (1, None) if n > 1 else (n, None)
        return None, 0
    if interpreter == "bun":  # `bun run x.js`, `bun --silent run <(…)`: as `bun x.js`
        k = next((j for j, a in enumerate(args) if not _SAFE_FLAGS["bun"].fullmatch(a)), n)
        if args[k : k + 1] == ["run"]:
            at, unmodelled = _interpreter_operands(interpreter, args[k + 1 :])
            return (None if at is None else at + k + 1), (None if unmodelled is None else unmodelled + k + 1)
    lang = next((k for k in _INLINE_FLAGS if interpreter.startswith(k)), "node" if interpreter == "nodejs" else "")
    python = interpreter.startswith(("python", "pypy"))
    inline = False
    i = 0
    while i < n:
        a = args[i]
        if a == "--":
            return (None if inline else min(i + 1, n)), None
        if a == "-" or not a.startswith("-"):
            return (None if inline else i), None
        if not python:
            cluster = r"-[nplaws]*[eE]" if lang == "perl" else r"-[nplaws]*e" if lang == "ruby" else r"(?!)"
            if a in _INLINE_FLAGS.get(lang, ()) or re.fullmatch(cluster, a):
                inline, i = True, i + 2
                continue
            if lang in _SAFE_FLAGS and _SAFE_FLAGS[lang].fullmatch(a):
                i += 1
                continue
            values = _INTERP_VALUES.get(lang, ())
            if a in values and not (i + 1 < n and _may_name_fd(args[i + 1])):
                i += 2  # `ruby -I lib`, `node -r mod`: the next word is its value
                continue
            if any(a.startswith(f"{v}=" if v.startswith("--") else v) for v in values) and not _may_name_fd(a):
                i += 1  # `-Ilib`, `--require=mod`
                continue
            # Not one it models, or a value that may be a substitution (`node -r <(…)`, `--require=<(…)`): code
            # the interpreter loads, so a script it runs.
            return None, i
        if a.startswith("--"):
            name, eq, _value = a.partition("=")
            if name == "--check-hash-based-pycs":
                i += 1 if eq else 2
                continue
            if a in ("--help", "--version", "--help-env", "--help-xoptions", "--help-all"):
                return None, None
            return None, i
        step = 1
        for j, ch in enumerate(a[1:], start=1):
            if ch == "c":
                return None, None  # an inline program: the words after it are its argv
            if ch == "m":
                from scout.kb.program_reads import STDIN_MODULES

                module = a[j + 1 :] or (args[i + 1] if i + 1 < n else "")
                after = i + 1 if a[j + 1 :] else i + 2
                if module in STDIN_MODULES:
                    return n, None  # `-m code`: a REPL that runs what stdin holds
                return None, (after if module.split(".")[0] in _SCRIPT_MODULES else None)
            if ch in "WX":
                step = 1 if a[j + 1 :] else 2
                break
            if ch not in _PY_NO_VALUE:
                return None, i
        i += step
    return (None if inline else n), None


def _inline_program_command(prefix: list[str], name: str, args: list[str], at: int, text: str) -> list[str]:
    """An interpreter's call with the script at ``args[at]`` (``len(args)``: none) given as an inline program
    instead: ``python3 -c TEXT a``, ``perl -e TEXT``, ``deno eval TEXT``, with the script's own arguments after it.
    What the gate judges a decoded script as, so it gets the ``-c`` analysis. Its options are dropped: they change
    nothing about what the program reads, and an inline-program parser may misread them (``python3 -IX dev``, a
    value that ends a cluster)."""
    if name == "deno":
        return [*prefix, "eval", text]
    flag = "-c" if name.startswith(("python", "pypy")) else "-r" if name == "php" else "-e"
    return [*prefix, flag, text, *args[at + 1 :]]


def _may_name_fd(word: str) -> bool:
    """Whether a script word may name a file descriptor a process substitution made: it spells one (``/dev/fd/63``,
    ``{/dev/fd/63,}``), or, in a command with one, it is an expansion whose value may be one (``for s in <(…); do sh
    $s``, ``a=<(…) sh -c 'sh $a'``) or isn't known."""
    if _FD_SCRIPT.search(_fd_normal(word)):
        return True
    known, guessed = _script_places(word)  # `cd /dev/fd && sh 63 <(…)`: one the gate can't read (not spelt)
    if _FD_SCRIPT.fullmatch(known or "") or any(_FD_SCRIPT.fullmatch(g) for g in guessed):
        return True
    if not _STATE["procsubs"] or not re.search(r"[$`]", word):
        return False
    return any(_FD_SCRIPT.search(_fd_normal(v)) or re.search(r"[$`]", v) for v in _substitute(word))


def _procsub_writer(body: str) -> str:
    """A process substitution's command as the writer of a pipe: itself when it is one command or a pipeline (its
    last member writes), else grouped (``{ printf a; printf b; }``), which the gate can't read as one text."""
    ops = [op for _, op in _segments_with_ops(body)[1:]]
    if all(op in ("|", "|&") for op in ops):
        return body
    return "{ " + body + "\n}"


def _procsub_script_escape(words: list[str], reads: list[str], procsubs: list[str], cwd: str, depth: int) -> str | None:
    """A shell, ``.``/``source`` or an interpreter given a process substitution as its script (``sh <(printf
    …)``, ``. <(…)``, ``bash -x <(…) a``, zsh's ``sh =(…)``, ``python3 <(…)``, ``sh {<(…),}``), its stdin (``sh <
    <(…)``, ``python3 - < <(…)``) or a startup file (``bash --rcfile <(…) -i``, ``BASH_ENV=<(…) bash -c …``,
    ``ENV=<(…) sh -i``): it runs what the substitution's command prints. A shell's is judged as that command piped
    into it is (``W | sh /dev/stdin a``, :func:`_shell_stdin_escape`); an interpreter's as the inline program
    ``printf``/``echo`` print, decoded (``python3 -c TEXT a``, ``perl -e TEXT``), so it gets the ``-c`` analysis.
    Any other writer is one the gate can't read, and refused. So is a script named by a file descriptor with no
    substitution in the segment to read it from (``env sh <(…)`` judged again as ``sh /dev/fd/63``), or through a
    variable (``for s in <(…); do sh $s``), where which substitution it is isn't known."""
    from scout.kb import raw_read
    from scout.kb.hook_paths import UNRESOLVED

    def runs_scripts(word: str) -> bool:
        return _INTERPRETER.match(_program(word)) is not None or _program(word) in (*_SHELLS, ".", "source")

    lead = 0
    while lead < len(words) and (
        _ASSIGN.match(words[lead]) or words[lead] in _KEYWORDS or _program(words[lead]) in _PREFIX
    ):
        lead += 1
    assignments = [(w.partition("=")[0], w.partition("=")[2]) for w in words[:lead] if _ASSIGN.match(w)]
    if lead < len(words) and not runs_scripts(words[lead]):
        # A launcher the loop doesn't know (`uv run python3 <(…)`, `env -i BASH_ENV=… bash -c …`): the first shell
        # or interpreter up to where raw_read's strip ends (which goes past a shell to its -c program).
        stripped = raw_read._strip(words)
        end = len(words) - len(stripped.words)
        if not stripped.words or words[end:] == stripped.words:
            lead = next((k for k in range(lead, min(end + 1, len(words))) if runs_scripts(words[k])), len(words))
            assignments += stripped.assignments
    if lead >= len(words) or not runs_scripts(words[lead]):
        return None
    name, args = _program(words[lead]), words[lead + 1 :]
    interpreter = _INTERPRETER.match(name) is not None
    piped = _PROCESS_FD in reads
    at: int | None = None
    operand: int | None = None  # its first operand: its script, unless an option said otherwise
    loose = False  # an interpreter's words the gate doesn't model, with a substitution among them or its stdin one
    startup: list[str] = []
    if name in (".", "source"):
        at = operand = 1 if args[:1] == ["--"] else 0
    elif name in _SHELLS:
        # Each way it may read its options (`sh -o x <(…)`): the first operand, without -c or -s, is its script.
        readings = _shell_readings(args, name)
        operand = next((r.at for r in readings if not (r.command or r.stdin) and r.at < len(args)), None)
        at = next(
            (r.at for r in readings if not (r.command or r.stdin) and r.at < len(args) and _may_name_fd(args[r.at])),
            None,
        )
        startup = [value for key, value in assignments if key in ("BASH_ENV", "ENV")]
        for k, a in enumerate(args[: min(r.at for r in readings)]):
            if a in _STARTUP_FILES and k + 1 < len(args):
                startup.append(args[k + 1])
            elif a.startswith(tuple(f"{f}=" for f in _STARTUP_FILES)):
                startup.append(a.partition("=")[2])
        startup = [value for value in startup if _may_name_fd(value)]
    else:
        at, unmodelled = _interpreter_operands(name, args)
        operand = at if at is not None and at < len(args) else None
        loose = unmodelled is not None and (piped or any(_may_name_fd(w) for w in args[unmodelled:]))
    unread = UNRESOLVED if _PROTECT is not None else None
    if piped and operand is not None and re.search(r"[$`]", args[operand]):
        return unread  # `x=/dev/fd/0; sh $x < <(…)`: its script may be its stdin
    if interpreter:
        # Its stdin is its program only when it runs no other (`python3 x.py < <(…)` reads it as data).
        piped = piped and at is not None and (at == len(args) or _stdin_named(args[at]))
    script = at is not None and at < len(args) and _may_name_fd(args[at])
    if not (script or piped or startup or loose):
        return None

    def spelt(word: str) -> bool:
        return _FD_SCRIPT.search(_fd_normal(word)) is not None and not re.search(r"[$`]", word)

    if not procsubs or (script and at is not None and not spelt(args[at])) or not all(map(spelt, startup)):
        return unread
    keep = [w for w in words[:lead] if not _FD_SCRIPT.search(_fd_normal(w))]  # not `BASH_ENV=/dev/fd/63` again
    # (the command a shell is judged as, the substitutions that may feed it, an interpreter's words and where its
    # script is among them)
    jobs: list[tuple[list[str], list[str], list[str], int]] = []
    if loose:  # any of them may be a script it runs: each one's program on its own (`ruby -E x <(…)`)
        jobs.append(([], procsubs, [], 0))
    elif script and at is not None:  # its script becomes its stdin: `sh /dev/stdin a`
        writers = procsubs
        # Its own substitution, where each word's /dev/fd/63 is one of them in order (`sh <(…) <(…)`: the first);
        # else any of them.
        fds = [k for k, w in enumerate(words) if w == _PROCESS_FD]
        if not piped and len(fds) == len(procsubs) and lead + 1 + at in fds:
            writers = [procsubs[fds.index(lead + 1 + at)]]
        jobs.append(([*keep, words[lead], *args[:at], "/dev/stdin", *args[at + 1 :]], writers, args, at))
    if piped and not loose:
        given = list(args)
        if operand is not None and _stdin_named(args[operand]):
            given[operand] = "/dev/stdin"  # as the pipe's judge knows it: not `/dev//stdin`
        jobs.append(([*keep, words[lead], *given], procsubs, given, len(args) if at is None else at))
    if startup:  # what it runs first, whatever its program: `W | bash`
        jobs.append(([words[lead]], procsubs, [], 0))
    verdicts: list[str | None] = []
    for command, writers, given, script_at in jobs:
        for body in writers:
            if not interpreter:
                text = f"{_procsub_writer(body)} | {shlex.join(command)}"
                verdicts.append(_run_escape(f"cd {shlex.quote(cwd)} && {text}" if cwd else text, depth + 1))
                continue
            # An interpreter's program: what one `printf`/`echo` of single-quoted or plain text prints.
            outside = re.sub(r"'[^']*'", "''", body)
            plain = re.match(r"\s*(?:echo|printf)\s", body) and not re.search(r"[|;&`\n$]", outside)
            texts = _fed_texts(body) if plain else []
            if not texts:
                verdicts.append(unread)
            for text in texts:
                inline = shlex.join(_inline_program_command([*keep, words[lead]], name, given, script_at, text))
                verdicts.append(_run_escape(f"cd {shlex.quote(cwd)} && {inline}" if cwd else inline, depth + 1))
    return _merge(verdicts)


def _shell_stdin_escape(
    segment: str, strings: list[str], fed: str | None, depth: int, args: list[str] | None = None, cwd: str = ""
) -> str | None:
    """A shell that runs its stdin (``sh <<EOF``, ``… | bash``): judge those commands, with the arguments it is
    given (``sh -s a b``) as their ``$1``…, in the folder the shell is in (``cd x && printf 'cat n' | sh`` reads
    ``x/n``). From a pipe, only what ``echo``/``printf``/``cat <<EOF`` feed it can be read; in a run anything else
    is unresolved."""
    programs = [*_segment_bodies(segment), *strings]
    readable = True
    # zsh feeds it the pipe and its here-strings both (MULTIOS: review of #1046, round 3); a stdin given as a list
    # of printers (_segment_checks' `given`) is read part by part.
    for part, _op in _segments_with_ops(fed) if fed is not None else []:
        if not part.strip():
            continue
        feeder = _tokens(_redirects(part)[0])
        printed = bool(feeder) and _program(feeder[0]) in ("echo", "printf")
        if printed:
            programs.append(" ".join(w for w in feeder[1:] if not w.startswith("-")))
            programs += _fed_texts(part)  # as it prints it: zsh's echo reads `\x72` as `r`
        piped = _segment_bodies(part)
        programs += piped
        readable = readable and (printed or bool(piped))
    if not readable:
        if _PROTECT is not None:  # a pipe it can't read, here-strings or not
            from scout.kb.hook_paths import UNRESOLVED

            return UNRESOLVED
    from scout.kb import raw_read

    # The shell joins `\<newline>` in what it reads, as the outer walk does for the command line: an unquoted
    # body's `know\\` gives it `know\` and a newline, one word with the next line (#911 review, round 8, B3).
    programs += [joined for p in programs if (joined := raw_read.join_continuations(p)) != p]
    scripts = [text for program in programs for text in _bind_script(program, args or [])]
    # A child shell: no pushd stack, and its own $OLDPWD or the caller's (_child_folders)
    return _merge([_child_escape(s, depth + 1, cwd) for s in scripts])
