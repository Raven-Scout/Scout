"""Programs that hand the files they read, or the text they print from them, to another program: the KB read gate's
judge of them in a scheduled run.

- ripgrep's ``--pre COMMAND`` runs COMMAND on every file it searches, the file's path its argument (``--pre-glob``
  only narrows which): ``rg --pre bash x docs`` runs each file under docs/ as a shell script. Its
  ``--hostname-bin`` runs a program too, and ``RIPGREP_CONFIG_PATH`` names a file of flags that may hold either.
- ugrep's ``--filter``, ``--pager`` and ``--view`` run commands on files or on what it prints; ``--config`` (``---``)
  reads flags from a file, and ``ug``/``ug+`` read ``.ugrep`` by default. The shell snapshot's ``grep`` is ugrep
  (scout.kb.raw_read.SHADOWED), so ``grep`` takes them too.
- ag's and ack's ``--pager``, ack's ``--ackrc`` and ``ACK_*`` variables. (ack also reads ``.ackrc`` files from the
  folders above unless given ``--noenv``; a run writing one is the write gate's to refuse.)
- man's pager (``-P``, ``--pager``, ``MANPAGER``, ``PAGER``, ``MANOPT``), which a shell runs on the rendered page,
  its ``-H`` browser and ``-C`` config file, and the formatters macOS's man (a shell script) evals on the page
  (``NROFF``, ``TROFF``, ``TBL``, ``EQN``, ``PIC``, ``REFER``, ``VGRIND``, their per-language forms, ``MANROFFSEQ``).
- less's (and so man's and more's) ``LESSOPEN``/``LESSCLOSE`` input preprocessor, ``LESS``/``LESSKEY*``, ``MORE``
  (which less reads when run as more), and a lesskey file or text (``-k``, ``--lesskey-src``, ``--lesskey-file``,
  ``--lesskey-content``, the default one under ``XDG_CONFIG_HOME``), whose ``#env`` section may set LESSOPEN.
- Any of these after a ``source FILE`` or ``. FILE`` earlier in the same command (the file may set any variable
  they read), or given a word from an expansion the walk can't follow (an array, the positionals, zsh's ``${=X}``,
  a changed IFS): the walk refuses those (scout.kb.live_run), as :func:`reads_env` and :func:`program` say.

A shell or interpreter there runs a file as a program, a file the run may have written, by a path the gate never
sees (the class of #840: script files run by a shell). Each is refused as :data:`RUNS_FILES`, failing closed: only a
plain decompressor (``--pre zcat``), a plain pager (``cat``, ``less -R``) and an empty value are allowed. A
``--pre`` (or ``--hostname-bin``) value that is a path outside the system's program folders is a script the run
names: it isn't refused here but handed back, so the walk judges ``SCRIPT FILE…`` as it judges that script run
directly.

Pure: the caller (scout.kb.live_run) hands in the command's words with its known variables put in, and every text
the walk has read, ANSI-C quotes decoded.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence

from scout.kb import raw_read

RUNS_FILES = "a program that hands the files it reads to another program"

# What a ``--pre`` may be by bare name: programs that only print a file's text.
_SAFE_PRE = frozenset({"cat", "zcat", "gzcat", "bzcat", "xzcat", "zstdcat", "lz4cat"})
_SAFE_HOSTNAME = frozenset({"hostname"})
# Where the system's own programs live: a path there is judged by its name, as a bare name is.
_SYSTEM_BINS = ("/bin/", "/usr/bin/", "/sbin/", "/usr/sbin/", "/usr/local/bin/", "/opt/homebrew/bin/")
# Programs that run a file they are given (or their stdin) as code, or run another program: a path to one of these
# is never a script the run wrote, whatever folder holds it.
_CODE_RUNNER = re.compile(
    r"(?:(?:ba|z|da|k|mk|ok|pdk|tc|c|ya|fi|x?)sh|ash|fish|busybox|rc|es|nu|elvish|xonsh|pwsh|powershell"
    r"|python|pypy|perl|ruby|irb|php|lua|luajit|tclsh|wish|expect|julia|r|rscript|node|nodejs|deno|bun|osascript"
    r"|swift|java|jshell|groovy|kotlin|scala|guile|racket|sbcl|ocaml|ghci|runghc|escript|elixir|awk|gawk|mawk|nawk"
    r"|sed|gsed|m4|make|gmake|env|genv|xargs|sudo|doas|nohup|nice|time|timeout|gtimeout|open|watch|parallel|script"
    r"|vim?|nvim|emacs|ed|ex|sqlite3|jq|uvx?|npx|pipx|ts-node|tsx|source|exec|eval|command|builtin)[0-9.]*"
)
# A pager the gate can read: cat, less or more, with option letters that only change how text shows (none that
# take a value, write a log, or read a key file).
_SAFE_PAGER = re.compile(
    r"\s*(?:/usr/bin/|/bin/)?(?:cat(?:\s+-[benstuv]+)*|(?:less|more)(?:\s+-[RrXFSsiInNKqQcCeEwWJmMaAdfgGLu]+)*)\s*"
)
_LESS_OPTIONS = re.compile(r"-?[RrXFSsiInNKqQcCeEwWJmMaAdfgGLu]*")


def _empty(value: str) -> bool:
    return value == ""


def _safe_pager(value: str) -> bool:
    return value == "" or _SAFE_PAGER.fullmatch(value) is not None


# The variables each program reads that name a command or a file of options, and what value of each is fine. A name
# ending in `_*` stands for itself and its per-language forms (`NROFF_ja_JP.UTF-8`).
_MAN_VARS: dict[str, Callable[[str], bool]] = {
    "MANPAGER": _safe_pager,
    "PAGER": _safe_pager,
    "MANOPT": _empty,
    # macOS's /usr/bin/man is a shell script: with these set it evals `$cattool | $TBL | $NROFF … | $MANPAGER`
    # on the page, and MANROFFSEQ picks the preprocessors it runs.
    "MANROFFSEQ": _empty,
    **{f"{tool}_*": _empty for tool in ("NROFF", "TROFF", "TBL", "EQN", "PIC", "REFER", "VGRIND")},
}
_LESS_VARS: dict[str, Callable[[str], bool]] = {
    "LESSOPEN": _empty,
    "LESSCLOSE": _empty,
    "LESS": lambda v: _LESS_OPTIONS.fullmatch(v) is not None,
    "LESSKEY": _empty,
    "LESSKEYIN": _empty,
    "LESSKEY_CONTENT": _empty,
    "LESSKEYIN_SYSTEM": _empty,
    "LESSKEY_SYSTEM": _empty,
    "XDG_CONFIG_HOME": _empty,  # where less looks for its default lesskey file
    "MORE": lambda v: _LESS_OPTIONS.fullmatch(v) is not None,  # less run as more reads its options from MORE
    "LESS_IS_MORE": _empty,
}
_ENV: dict[str, dict[str, Callable[[str], bool]]] = {
    "rg": {"RIPGREP_CONFIG_PATH": _empty},
    "ack": {"ACKRC": _empty, "ACK_OPTIONS": _empty, "ACK_PAGER": _safe_pager, "ACK_PAGER_COLOR": _safe_pager},
    "man": {**_MAN_VARS, **_LESS_VARS},
    "less": _LESS_VARS,
    "more": _LESS_VARS,
}
# A value as the shell reads it after `NAME=`: single-quoted, double-quoted with nothing the shell fills in, or bare.
_VALUE = re.compile(r"'([^']*)'|\"([^\"$`\\]*)\"|([^\s;&|()<>'\"`$\\]*)")
_VALUE_END = re.compile(r"[\s;&|)]|$")

# ugrep's long options that run a command or read flags from a file. ugrep also takes an unambiguous prefix of a
# long option: any prefix of three letters or more is read as the option (an ambiguous one fails, which is fine).
_UGREP_RUNS = ("filter", "pager", "view", "config")
# man's options that take a value (macOS's man and man-db's; man-db's -T, -X and -H take one only attached), and its
# long ones that run something.
_MAN_VALUES = set("MPSsmpCRLeErTX")
_MAN_RUNS = ("pager", "html", "config-file")
# less's options that take a value (the rest of the word, or the next word), and its long ones that read a lesskey
# file or text: a lesskey's `#env LESSOPEN=|…` runs the file being read. less takes an unambiguous prefix of a long
# option.
_LESS_VALUES = set("bhjkoOpPtTxyzD#")
_LESSKEY_LONG = ("lesskey-file", "lesskey-src", "lesskey-content")
# The programs judged here: each parses options, so a word that becomes `--pre bash` or `-P bash` matters.
_PROGRAMS = frozenset({"rg", "ugrep", "ag", "ack", "man", "less", "more", "ug", "ug+"})


def _unwrapped(words: list[str]) -> list[str]:
    """``words`` with what runs the next word as a prefix the gate strips: Homebrew's ``gxargs`` as ``xargs``, and
    ``busybox`` dropped before its applet (``busybox xargs rg x``)."""
    words = list(words)
    for _ in range(len(words)):
        rest = raw_read._strip(words).words
        at = len(words) - len(rest)
        head = raw_read.program_name(raw_read._unquoted(rest[0]).rsplit("/", 1)[-1]) if rest else ""
        if head == "busybox" and len(rest) > 1:
            del words[at]
        elif head == "gxargs":
            words[at] = "xargs"
        else:
            break
    return words


def _name(words: list[str]) -> tuple[str, str, list[str]] | None:
    """The program ``words`` run (prefixes stripped, :func:`_unwrapped`; the shell snapshot's grep as ugrep), as it
    was called, and its arguments unquoted; None when nothing runs."""
    stripped = raw_read._strip(_unwrapped(words))
    if not stripped.words:
        return None
    word = stripped.words[0]
    called = raw_read.program_name(raw_read._unquoted(word).rsplit("/", 1)[-1])
    name = raw_read._command_name(word)
    if name in raw_read.SHADOWED and raw_read.SHADOWED[name] == "ugrep":
        name = "ugrep"  # the shell snapshot's grep is ugrep: it takes ugrep's options
    return name, called, [raw_read._unquoted(a) for a in stripped.words[1:]]


# Programs that add words to the command they run, read from their input (or a file the run may write).
_FEEDERS = frozenset({"xargs", "gxargs", "parallel"})
_REPLACE_FLAGS = re.compile(r"-[IJi].*|--replace(?:=.*)?")


def _fed(words: list[str]) -> str | None:
    """``xargs``/``parallel`` when one runs ``words``' program with words of its input added, unless every one
    of them lands past a ``--`` the program is given last (``xargs rg PATTERN --``), as operands; else None.
    (Not even ``xargs -0`` from ``find -print0``: nothing says the names it reads start with a folder.)"""
    words = _unwrapped(words)
    stripped = raw_read._strip(words)
    prefix = words[: len(words) - len(stripped.words)]
    feeder = next(
        (b for w in prefix if (b := raw_read.program_name(raw_read._unquoted(w).rsplit("/", 1)[-1])) in _FEEDERS), None
    )
    if feeder is None:
        return None
    replaces = any(_REPLACE_FLAGS.fullmatch(raw_read._unquoted(w)) for w in prefix)
    if feeder == "parallel" or replaces or raw_read._unquoted(stripped.words[-1]) != "--":
        return feeder
    return None


def _no_config(args: list[str]) -> bool:
    """Whether ``rg args`` is given ``--no-config`` as an option (not as a pattern, a value or past ``--``)."""
    return any(flag == "--no-config" for flag, _ in raw_read._options("rg", args))


def program(words: list[str]) -> str | None:
    """The program judged here that ``words`` run, else None."""
    found = _name(words)
    if found is None:
        return None
    name, called, _ = found
    return name if name in _PROGRAMS else called if called in _PROGRAMS else None


def reads_env(words: list[str]) -> str | None:
    """The program ``words`` run when it reads a variable that may make it run a file (so a sourced file may set
    one), else None. ``rg --no-config`` reads none."""
    name, _, args = _name(words) or ("", "", [])
    if name not in _ENV or (name == "rg" and _no_config(args)):
        return None
    return name


def runs_files_form(words: list[str], texts: Sequence[str]) -> tuple[str | None, list[list[str]]]:
    """For a command's ``words`` (its prefixes, ``xargs`` and ``env X=1`` among them, not yet stripped): the form a
    scheduled run is refused under (:data:`RUNS_FILES`, then what it was), else None; and the commands the walk
    should judge in its place (``[script, *files]`` for a ``--pre ./script``). ``texts``: every text the walk has
    read for this call, nested ones too, for the variables a program reads."""
    found = _name(words)
    if found is None:
        return None, []
    name, called, args = found
    if called in ("ug", "ug+"):
        return _form("ug reads .ugrep"), []  # ug is `ugrep --config`: flags from a file the run may write
    feeder = _fed(words) if (name in _PROGRAMS or called in _PROGRAMS) else None
    if feeder is not None:
        # `cat docs/list | xargs rg x`: the words xargs adds may be options (`--pre=bash`) the gate never sees.
        return _form(f"{feeder} {name} with words from its input before a --"), []
    env = _ENV.get(name)
    if env is not None:
        skip = name == "rg" and _no_config(args)
        bad = _env_named(texts, env, skip=skip)
        if bad is not None:
            return _form(bad), []
    if name == "rg":
        return _rg(args)
    if name == "ugrep":
        return _ugrep(args), []
    if name in ("ag", "ack"):
        return _pager_option(name, args), []
    if name == "man":
        return _man(args), []
    if name in ("less", "more"):
        return _less(name, args), []
    return None, []


def _form(detail: str) -> str:
    return f"{RUNS_FILES} ({detail})"


def _env_named(texts: Sequence[str], judges: dict[str, Callable[[str], bool]], *, skip: bool) -> str | None:
    """The first variable of ``judges`` a text names other than as ``NAME=<value>`` with a value its judge passes:
    set, exported, read, unset or named in a way the gate can't follow (``MAN''PAGER``), anywhere in the command."""
    if skip:
        return None
    for key, judge in judges.items():
        name = key.removesuffix("_*")
        langs = r"(?:_[A-Za-z0-9_.@-]*)?" if key.endswith("_*") else ""
        pattern = re.compile(rf"(?<![A-Za-z0-9_]){name}{langs}(?![A-Za-z0-9_])")
        for text in texts:
            found = list(pattern.finditer(text))
            if len(pattern.findall(raw_read._unquoted(text))) > len(found):
                return name  # spelled with quotes or backslashes in it: the gate reads none of those
            for m in found:
                rest = text[m.end() :]
                value = _VALUE.match(rest[1:]) if rest.startswith("=") else None
                if value is None or not _VALUE_END.match(rest[1 + value.end() :]):
                    return name
                if not judge(next(g for g in value.groups() if g is not None)):
                    return f"{m[0]}={value[0]}"
    return None


def _rg(args: list[str]) -> tuple[str | None, list[list[str]]]:
    scripts: list[list[str]] = []
    for flag, value in raw_read._options("rg", args):
        if flag not in ("--pre", "--hostname-bin"):
            continue
        if value is None:
            return _form(f"rg {flag} with no value"), []
        found = _program(value, _SAFE_PRE if flag == "--pre" else _SAFE_HOSTNAME)
        if found is False:
            return _form(f"rg {flag} {value}"), []
        if found is not True:
            scripts.append([found, *_rg_paths(args)] if flag == "--pre" else [found])  # --hostname-bin: no operand
    return None, scripts


def _rg_paths(args: list[str]) -> list[str]:
    """What ``rg args`` searches: its operands, past the pattern unless a flag gives that; ``.`` when none."""
    words = raw_read._operands("rg", args)
    operands, ended = [], False
    for w in words:
        if w == "--" and not ended:
            ended = True
        elif ended or not w.startswith("-") or w == "-":
            operands.append(w)
    given = any(f in raw_read._PROGRAM_FIRST["rg"] for f, _ in raw_read._options("rg", args))
    paths = operands if given else operands[1:]
    return paths or ["."]


def _program(value: str, safe: frozenset[str]) -> bool | str:
    """True when ``value`` names a program in ``safe`` (by name, or by its path in a system folder), or is empty;
    False when it is anything else the gate can't read; a path to a script (outside the system's folders, not a
    shell, interpreter or runner by name) is returned for the walk to judge as that script's run."""
    if value == "":
        return True
    if re.search(r"[^A-Za-z0-9_./+@%,:=~-]", value):
        return False  # a value the shell fills in, or several words: nothing the gate can name
    base = raw_read.program_name(value.rsplit("/", 1)[-1])
    if "/" not in value:
        return base in safe
    path = os.path.normpath(value)
    if path.startswith(_SYSTEM_BINS):
        return base in safe
    if _CODE_RUNNER.fullmatch(base):
        return False
    return value


def _ugrep(args: list[str]) -> str | None:
    for flag, value in raw_read._options("ugrep", args):
        if flag.startswith("---"):
            return _form(f"ugrep {flag}")  # `---FILE`: ugrep's --config=FILE
        if not flag.startswith("--"):
            continue
        name = flag[2:]
        hit = next((o for o in _UGREP_RUNS if o == name or (len(name) >= 3 and o.startswith(name))), None)
        if hit is None:
            continue
        if hit == "pager" and (value is None or _safe_pager(value)):
            continue  # `--pager` alone is `less -R`
        return _form(f"ugrep {flag}" + (f"={value}" if value is not None else ""))
    return None


def _pager_option(name: str, args: list[str]) -> str | None:
    for flag, value in raw_read._options(name, args):
        if flag == "--ackrc" and name == "ack":
            return _form("ack --ackrc")
        if flag == "--pager" and not (value is not None and _safe_pager(value)):
            return _form(f"{name} --pager {value}")
    return None


def _less(name: str, args: list[str]) -> str | None:
    """A lesskey file or text given on the command line (``-k FILE``, ``--lesskey-src=FILE``): its ``#env`` section
    may set LESSOPEN, which runs every file less reads."""
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            break
        if a.startswith("--"):
            option = a[2:].partition("=")[0]
            if len(option) >= 2 and any(o.startswith(option) for o in _LESSKEY_LONG):
                return _form(f"{name} {a}")
        elif a.startswith("-") and len(a) > 1:
            for j, ch in enumerate(a[1:], 1):
                if ch == "k":
                    return _form(f"{name} -k")
                if ch in _LESS_VALUES:
                    if j + 1 == len(a):
                        i += 1  # the value is the next word
                    break
    return None


def _man(args: list[str]) -> str | None:
    i, ended = 0, False
    while i < len(args):
        a = args[i]
        i += 1
        if ended or not a.startswith("-") or a == "-":
            continue
        if a == "--":
            ended = True
        elif a.startswith("--"):
            name, eq, value = a[2:].partition("=")
            hit = next((o for o in _MAN_RUNS if len(name) >= 2 and o.startswith(name)), None)
            if hit is None:
                continue
            if hit == "pager":
                if not eq and i < len(args):
                    value, i = args[i], i + 1
                if _safe_pager(value):
                    continue
                return _form(f"man --pager {value}")
            return _form(f"man {a}")
        else:
            for j, ch in enumerate(a[1:], 1):
                if ch == "H":
                    return _form("man -H")  # man-db's html browser
                if ch not in _MAN_VALUES:
                    continue
                value = a[j + 1 :]
                if not value and ch not in "XHT" and i < len(args):  # man-db's -X, -H, -T: attached only
                    value, i = args[i], i + 1
                if ch == "C":
                    return _form("man -C")  # man-db's config file: it defines the pager and the formatters
                if ch == "P" and not _safe_pager(value):
                    return _form(f"man -P {value}")
                break
    return None
