"""Which lines of its brain file a run's shell command returned, from the command and its output (#930).

:mod:`scout.brain_reads` asks two things of a command that names a brain file. :func:`parts` says what each part of it
can print of the file, without running anything. :func:`returned` then looks for those lines in the output the session
got, and says which it found and whether that is all the command returned.

**Both must agree.** A line counts only when the output shows that line's text where the command says it would be:

- ``sed -n 'A,Bp'``, ``head``, ``tail``, ``cat`` and ``awk 'NR>A'`` name their lines, and the output must hold them, in
  order;
- ``grep -n`` and ``rg -n`` number theirs, context lines too, and the file must have that text at that number.

A filter that keeps whole lines (``| head -30``, ``| awk -F: '$1>900'``) is followed. Everything else (a loop, a
variable, a pipe that reshapes the text, ``grep`` without ``-n``) is *unknown*: it adds no lines, and the caller must
not call the rest of the file unread. So is a command this small reader of shell syntax can't follow.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from scout.run_start import BRAIN_FILES

FILES = tuple(BRAIN_FILES.values())
_NAMED_RE = re.compile(r"(?<![\w.-])(" + "|".join(map(re.escape, FILES)) + r")(?!\.?[\w-])")

# The brain file a path names from a folder, or None.
Brain = Callable[[str, str], str | None]
# What a filter keeps of the lines it is given.
Step = Callable[[list[int]], list[int]]


# ----- shell syntax -----------------------------------------------------------------------------------------------


class _Odd(Exception):
    """Syntax this module doesn't follow."""


@dataclass(frozen=True)
class _Word:
    text: str
    expands: bool = False  # holds a variable or a command's output, so its text isn't what the program gets
    splits: bool = False  # and outside quotes, so it can be any number of words

    @property
    def runs_a_command(self) -> bool:
        return self.expands and ("$(" in self.text or "`" in self.text)


@dataclass
class _Redirect:
    fd: str
    op: str
    target: _Word = _Word("")  # a here-document's is its text


@dataclass
class _Stage:
    """One program of a pipeline."""

    words: list[_Word] = field(default_factory=list)
    redirects: list[_Redirect] = field(default_factory=list)


_REDIRECT_RE = re.compile(r"&>>?|<<<|<<-?|<>|<&|<\(|>\(|>>|>&|>\||<|>")
_OPERATOR_RE = re.compile(r";;|;|&&|\|\||\|&|&|\||\(|\)")
_DELIMITER_RE = re.compile(r"""[ \t]*(?:'([^'\n]+)'|"([^"\n]+)"|(\\?)([\w.-]+))(?=[\s;&|<>)]|$)""")
_VARIABLE_RE = re.compile(r"[A-Za-z0-9_?$!#@*-]")


def _past(text: str, at: int, close: str) -> int:
    """The index after the ``close`` that ends what was opened just before ``at``."""
    while at < len(text):
        c = text[at]
        if c == "\\":
            at += 2
        elif c == close:
            return at + 1
        elif close == "}" and c in "'\"" or text.startswith("<<", at):
            raise _Odd
        elif c == "'" and close != '"':
            at = text.find("'", at + 1) + 1
            if not at:
                raise _Odd
        elif c == '"':
            at = _past(text, at + 1, '"')
        elif c == "`":
            at = _past(text, at + 1, "`")
        elif text.startswith(("$(", "${"), at):
            at = _past(text, at + 2, ")" if text[at + 1] == "(" else "}")
        elif c == "(" and close == ")":
            at = _past(text, at + 1, ")")
        else:
            at += 1
    raise _Odd


def _lex(text: str) -> list[_Word | _Redirect | str]:
    """``text`` as words, redirects and operators; a newline is a ``;``. Raises :class:`_Odd`."""
    out: list[_Word | _Redirect | str] = []
    docs: list[tuple[_Redirect, re.Match[str], bool]] = []  # here-documents whose text starts on the next line
    word: str | None = None
    expands = splits = quoted = False
    at = 0

    def end_word() -> None:
        nonlocal word, expands, splits, quoted
        if word is not None:
            out.append(_Word(word, expands, splits))
        word, expands, splits, quoted = None, False, False, False

    def dollar(at: int, in_quotes: bool) -> int:
        """Take the expansion, or the plain ``$``, at ``at``."""
        nonlocal word, expands, splits
        c, after = text[at], text[at + 1 : at + 2]
        if c == "$" and after in ("'", '"') and after and not in_quotes:
            raise _Odd
        end = at + 1
        if c == "`":
            end = _past(text, at + 1, "`")
        elif after in ("(", "{") and after:
            end = _past(text, at + 2, ")" if after == "(" else "}")
        elif not _VARIABLE_RE.match(after):
            word = (word or "") + "$"
            return end
        word = (word or "") + text[at:end]
        expands, splits = True, splits or not in_quotes
        return end

    while at < len(text):
        c = text[at]
        if c in " \t":
            end_word()
            at += 1
        elif c == "\n":
            end_word()
            out.append(";")
            at += 1
            for redirect, name, tabs in docs:
                delimiter = name.group(1) or name.group(2) or name.group(4)
                body: list[str] = []
                while True:
                    if at >= len(text):
                        raise _Odd
                    line, _, _ = text[at:].partition("\n")
                    at += len(line) + 1
                    if (line.lstrip("\t") if tabs else line) == delimiter:
                        break
                    body.append(line)
                redirect.target = _Word("\n".join(body))
                if delimiter == name.group(4) and not name.group(3) and re.search(r"`|\$\(", redirect.target.text):
                    raise _Odd  # an unquoted delimiter: the shell runs the commands in the text
            docs = []
        elif c == "#" and word is None:
            at = text.find("\n", at) if "\n" in text[at:] else len(text)
        elif c == "\\":
            if at + 1 >= len(text):
                raise _Odd
            if text[at + 1] != "\n":
                word, quoted = (word or "") + text[at + 1], True
            at += 2
        elif c == "'":
            if (end := text.find("'", at + 1)) < 0:
                raise _Odd
            word, quoted = (word or "") + text[at + 1 : end], True
            at = end + 1
        elif c == '"':
            word, quoted = word or "", True
            at += 1
            while text[at : at + 1] != '"':
                if at >= len(text):
                    raise _Odd
                if text[at] in "$`":
                    at = dollar(at, True)
                elif text[at] == "\\" and text[at + 1 : at + 2] in ("$", "`", '"', "\\", "\n"):
                    word = (word or "") + text[at + 1].replace("\n", "")
                    at += 2
                else:
                    word = (word or "") + text[at]
                    at += 1
            at += 1
        elif c in "$`":
            at = dollar(at, False)
        elif m := _REDIRECT_RE.match(text, at):
            fd = ""
            if word is not None and word.isdigit() and not quoted:
                fd, word = word, None
            end_word()
            at = m.end()
            redirect = _Redirect(fd, m.group())
            if redirect.op in ("<(", ">("):
                raise _Odd
            if redirect.op in ("<<", "<<-"):
                if (d := _DELIMITER_RE.match(text, at)) is None:
                    raise _Odd
                at = d.end()
                docs.append((redirect, d, redirect.op == "<<-"))
            out.append(redirect)
        elif m := _OPERATOR_RE.match(text, at):
            end_word()
            if m.group() == ";;":
                raise _Odd
            out.append(m.group())
            at = m.end()
        else:
            word = (word or "") + c
            at += 1
    end_word()
    if docs:
        raise _Odd
    return out


def _pipelines(text: str) -> list[tuple[int, list[_Stage]]]:
    """``text``'s pipelines, each with how many parentheses it is in. Raises :class:`_Odd`."""
    found: list[tuple[int, list[_Stage]]] = []
    depth = 0
    stages = [_Stage()]
    wants: _Redirect | None = None  # a redirect whose target comes next
    for token in [*_lex(text), ";"]:
        if isinstance(token, _Word):
            if wants:
                wants.target, wants = token, None
            else:
                stages[-1].words.append(token)
            continue
        if wants:
            raise _Odd
        if isinstance(token, _Redirect):
            stages[-1].redirects.append(token)
            wants = None if token.op in ("<<", "<<-") else token
        elif token in ("|", "|&"):
            stages.append(_Stage())
        else:
            if token == "(" and stages[-1].words:
                raise _Odd  # a function or an array
            found.append((depth, stages))
            stages = [_Stage()]
            depth += (token == "(") - (token == ")")
            if depth < 0:
                raise _Odd
    if depth:
        raise _Odd
    return found


# ----- what a program prints of a file ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Source:
    """A part of a command that prints lines of one brain file."""

    file: str
    operand: str  # the file as the command spells it: what ``grep`` puts before its lines
    numbered: bool  # each line comes with its number; else ``steps`` say which lines they are
    steps: tuple[Step, ...] = ()
    renumbered: bool = False  # a second ``grep -n`` put its own number first
    cap: int | None = None  # ``cut -c1-N``


@dataclass(frozen=True)
class Parts:
    """What a command can print of the brain files."""

    sources: tuple[Source, ...] = ()
    unknown: frozenset[str] = frozenset()  # files it may print in a way that can't be followed
    mixed: frozenset[str] = frozenset()  # files it also names a namesake of, elsewhere
    talks: bool = False  # something else in it prints too
    numbers: bool = False  # and may print lines that start with a number, as ``grep -n`` does
    beside: tuple[str, ...] = ()  # the other files it searches with a brain file: their lines start with their names

    def silent(self, file: str) -> bool:
        """It prints none of ``file``'s text."""
        return file not in self.unknown and all(s.file != file for s in self.sources)


UNKNOWN = Parts(unknown=frozenset(FILES))

_GREPS = frozenset(("grep", "egrep", "fgrep", "ugrep", "rg"))
_SUMS = frozenset("wc cksum md5 md5sum shasum sha1sum sha256sum sum".split())
# Programs that print none of the text of a file they are given, or of their input.
_SILENT = _SUMS | frozenset("ls stat file du test [ [[ touch basename dirname realpath true : cd mkdir".split())
_SAY = frozenset(("echo", "printf", "git-safe-commit.sh"))  # print what they are told, or what they did
_QUIET = frozenset(("cd", "mkdir", "touch", "true", ":", "export", "test", "[", "[["))  # print nothing at all
_GIT_SILENT = frozenset(("add", "commit", "status", "ls-files", "hash-object"))
_LEADING = frozenset(("if", "then", "elif", "else", "while", "until", "do", "{", "!", "time"))
_BLOCKS = (_LEADING - {"!", "time"}) | frozenset("for case select function fi done esac }".split())
# What a pipe can feed a file's name to without opening that file.
_FILTERS = _GREPS | _SILENT | frozenset("head tail sed awk gawk cut sort uniq tr cat tee column less more".split())
_ASSIGN_RE = re.compile(r"[A-Za-z_]\w*\+?=")

_GREP_LONG = frozenset(
    "line-number ignore-case extended-regexp basic-regexp fixed-strings perl-regexp word-regexp line-regexp "
    "invert-match with-filename no-filename no-messages no-heading smart-case text recursive "
    "color=never color=auto colour=never colour=auto".split()
)
_GREP_VALUES = frozenset("regexp after-context before-context context max-count exclude exclude-dir type".split())
_GREP_SILENT = frozenset("count quiet silent files-with-matches files-without-match".split())


@dataclass
class _Grep:
    silent: bool = False
    numbered: bool = False
    operands: list[_Word] = field(default_factory=list)


def _grep(program: str, args: Sequence[_Word]) -> _Grep | None:
    """What a search prints; None when an option isn't one of those known to keep whole lines."""
    flags = "niFPwxvHIsSa" if program == "rg" else "niEFGPwxvHhsaIrR"
    silent = "clq" if program == "rg" else "clLq"
    got = _Grep()
    pattern = False  # given by an option
    options = True
    left = iter(args)
    for word in left:
        arg = word.text
        if not (options and arg.startswith("-") and len(arg) > 1):
            if word.splits:
                return None
            got.operands.append(word)
        elif word.expands:
            return None
        elif arg == "--":
            options = False
        elif arg.startswith("--"):
            name, eq, _ = arg[2:].partition("=")
            if name in ("include", "glob"):
                return None  # which files it searches, so a brain file may be one
            if name in _GREP_VALUES:
                if not eq and next(left, None) is None:
                    return None
                pattern |= name == "regexp"
            elif arg[2:] in _GREP_SILENT:
                got.silent = True
            elif arg[2:] not in _GREP_LONG:
                return None
            got.numbered |= name == "line-number"
        elif not re.fullmatch(r"-\d+", arg):
            for i, letter in enumerate(arg[1:], 2):
                if letter in "eABCm":
                    if not arg[i:] and next(left, None) is None:
                        return None
                    pattern |= letter == "e"
                    break
                if letter in silent:
                    got.silent = True
                elif letter not in flags:
                    return None
                got.numbered |= letter == "n"
    if not pattern:
        if not got.operands:
            return None
        got.operands.pop(0)
    return got


def _first(n: int) -> Step:
    return lambda lines: lines[:n]


def _last(n: int) -> Step:
    return lambda lines: lines[-n:] if n else []


def _from(n: int) -> Step:
    return lambda lines: lines[max(n - 1, 0) :]


def _head_tail(program: str, args: Sequence[str]) -> tuple[Step, list[str]] | None:
    n = "10"
    files: list[str] = []
    left = iter(args)
    for arg in left:
        if arg == "--":
            files += left
        elif m := re.fullmatch(r"-(?:n|-lines=)?(\+?\d+)", arg):
            n = m.group(1)
        elif arg in ("-n", "--lines"):
            n = next(left, "")
        elif arg.startswith(("-", "+")):
            return None
        else:
            files.append(arg)
    if not re.fullmatch(r"\+?\d{1,9}", n) or (program == "head" and n.startswith("+")):
        return None
    return (_first if program == "head" else _from if n.startswith("+") else _last)(int(n)), files


_SED_RE = re.compile(r"(\d{1,9}|\$)(?:,(\d{1,9}|\$))?p|(\d{1,9})q")


def _sed(args: Sequence[str]) -> tuple[Step, list[str]] | None:
    quiet, options = False, True
    scripts: list[str] = []
    rest: list[str] = []
    left = iter(args)
    for arg in left:
        if options and arg == "--":
            options = False
        elif options and (m := re.fullmatch(r"-([nEr]*)(e?)", arg)) and arg != "-":
            quiet |= "n" in m.group(1)
            if m.group(2):
                scripts.append(next(left, ""))
        elif options and arg.startswith("-"):
            return None
        else:
            rest.append(arg)
    if not scripts:
        scripts, rest = rest[:1], rest[1:]
    commands: list[tuple[str, str, str]] = []
    for piece in re.split(r"[;\n]", "\n".join(scripts)):
        if not piece.strip():
            continue
        if (m := _SED_RE.fullmatch(piece.strip().replace(" ", ""))) is None:
            return None
        commands.append((m.group(1) or "", m.group(2) or "", m.group(3) or ""))
    if not commands or len(commands) > 50:
        return None

    def step(lines: list[int]) -> list[int]:
        out: list[int] = []
        for at, line in enumerate(lines, 1):
            stop = False
            for start, end, quits in commands:
                if quits:
                    if stop := at == int(quits):
                        break
                    continue
                low = len(lines) if start == "$" else int(start)
                high = len(lines) if end == "$" else int(end or low)
                if at == low or low <= at <= high:
                    out.append(line)
            if not quiet:
                out.append(line)
            if stop:
                break
        return out

    return step, rest


_AWK_TEST = r"\s*(NR|\$1)\s*(<=|>=|==|<|>)\s*(\d{1,9})\s*"
_AWK_RE = re.compile(rf"{_AWK_TEST}(?:&&{_AWK_TEST})*(?:\{{\s*print\s*(?:\$0)?\s*\}}\s*)?")
_COMPARE: dict[str, Callable[[int, int], bool]] = {
    "<": lambda a, b: a < b,
    ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b,
    ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b,
}


def _awk(args: Sequence[str]) -> tuple[Step | None, list[str]] | None:
    """A program that only tests the line's number or its first field. The step is None when it tests the field."""
    left = list(args)
    if left[:1] == ["-F"]:
        left = left[2:]
    elif left and left[0].startswith("-F"):
        left = left[1:]
    if not left or not _AWK_RE.fullmatch(left[0]):
        return None
    tests = [(a, _COMPARE[op], int(n)) for a, op, n in re.findall(_AWK_TEST, left[0])]
    if any(a != "NR" for a, _, _ in tests):
        return None, left[1:]
    return lambda lines: [x for at, x in enumerate(lines, 1) if all(t(at, n) for _, t, n in tests)], left[1:]


def _program(stage: _Stage) -> tuple[str, list[_Word]]:
    """The program a stage runs and its arguments, past keywords and assignments."""
    words = list(stage.words)
    while words and (words[0].text in _LEADING or words[0].text == "command" or _ASSIGN_RE.match(words[0].text)):
        words.pop(0)
    return (os.path.basename(words[0].text), words[1:]) if words and not words[0].expands else ("", words)


def _plain(program: str, args: Sequence[_Word]) -> tuple[Step | None, list[str]] | None:
    """What ``sed``, ``head``, ``tail``, ``awk`` or ``cat`` keeps of its one input, and the files it is given."""
    if any(w.expands for w in args):
        return None
    texts = [w.text for w in args]
    if program in ("head", "tail"):
        return _head_tail(program, texts)
    if program == "sed":
        return _sed(texts)
    if program in ("awk", "gawk"):
        return _awk(texts)
    if program == "cat" and not any(t.startswith("-") for t in texts):
        return lambda lines: lines, texts
    return None


def _silent(program: str, args: Sequence[_Word]) -> bool:
    """The program prints none of the text of its files or its input."""
    if program in _GREPS:
        return (got := _grep(program, args)) is not None and got.silent
    return program in _SILENT or program == "git" and bool(args) and args[0].text in _GIT_SILENT


def _filtered(source: Source, program: str, args: Sequence[_Word]) -> Source | None:
    """``source`` after a pipe into ``program``; None when what's left can't be followed."""
    if program in _GREPS:
        got = _grep(program, args)
        if not source.numbered or got is None or got.operands or source.renumbered and got.numbered:
            return None
        return replace(source, renumbered=source.renumbered or got.numbered)
    if program == "cut":
        m = re.fullmatch(r"-c ?1?-(\d{1,6})", " ".join(w.text for w in args))
        if m is None or any(w.expands for w in args):
            return None
        return replace(source, cap=min(int(m.group(1)), source.cap or 10**6))
    if program == "sort" and source.numbered and all(re.fullmatch(r"-[rnu]+", w.text) for w in args):
        return source
    if (kept := _plain(program, args)) is None or kept[1]:
        return None
    if source.numbered:
        return source  # whichever lines it keeps, the output shows their numbers
    return replace(source, steps=(*source.steps, kept[0])) if kept[0] else None


def _names(text: str) -> set[str]:
    return {m.group(1) for m in _NAMED_RE.finditer(text)}


def _stage_reads(
    stage: _Stage, resolve: Callable[[str], str | None], out: dict[str, set[str]]
) -> tuple[list[Source], list[str]]:
    """The sources one stage is, and the other files it searches with them. Adds to ``out``'s ``unknown`` and
    ``mixed``."""
    program, args = _program(stage)
    named = set().union(*(_names(w.text) for w in stage.words), *(_names(r.target.text) for r in stage.redirects))
    if not named:
        return [], []
    fed = {n for r in stage.redirects if r.op in ("<<", "<<-", "<<<") for n in _names(r.target.text)}
    commands = {n for w in stage.words if w.runs_a_command for n in _names(w.text)}
    if commands:
        out["unknown"] |= named
        return [], []
    if _silent(program, args) or program in _SAY:
        return [], []
    if fed and program in ("cat", "tee", "scoutctl") and not any(_names(w.text) for w in args):
        return [], []  # its own text, or text handed to a Scout command: not the file's
    files = [r.target for r in stage.redirects if r.op == "<"]
    sources: list[Source] = []
    if program in _GREPS and (got := _grep(program, args)) is not None:
        operands = got.operands or files
        if not got.numbered:
            out["unknown"] |= set().union(*(_names(w.text) for w in operands))
            return [], []
        beside = []
        for word in operands:
            if (name := None if word.expands else resolve(word.text)) is not None:
                sources.append(Source(name, word.text, True))
            else:
                beside.append(word.text)
                out["mixed"] |= _names(word.text)
        return sources, beside
    kept = _plain(program, args)
    if kept is not None and kept[0] is not None:
        operands = [_Word(t) for t in kept[1]] or files
        if len(operands) == 1 and not operands[0].expands and (name := resolve(operands[0].text)) is not None:
            return [Source(name, operands[0].text, False, (kept[0],))], []
    out["unknown"] |= named
    return [], []


def _sent(stages: Sequence[_Stage]) -> str:
    """Where a pipeline's text goes: ``""`` to the session, ``nowhere``, or ``elsewhere`` (a file)."""
    where = ""
    for stage in stages:
        for r in stage.redirects:
            if r.op.startswith("<") or r.fd not in ("", "1"):
                continue
            where = "nowhere" if r.target.text == "/dev/null" else where or "elsewhere"
    return where


def parts(command: str, cwd: str, brain: Brain) -> Parts:
    """What ``command``, run in ``cwd``, can print of the brain files."""
    try:
        pipelines = _pipelines(command)
    except (_Odd, RecursionError):
        return UNKNOWN
    here: str | None = cwd
    blocks = any(s.words and s.words[0].text in _BLOCKS for _, stages in pipelines for s in stages)
    sources: list[Source] = []
    out: dict[str, set[str]] = {"unknown": set(), "mixed": set()}
    talks = numbers = False
    beside: list[str] = []

    def resolve(path: str) -> str | None:
        return brain(path, here) if here is not None else brain(path, "/") if path.startswith(("/", "~")) else None

    for depth, stages in pipelines:
        programs = [_program(s) for s in stages]
        where = _sent(stages)
        found: list[Source] = []
        for i, stage in enumerate(stages):
            mine: dict[str, set[str]] = {"unknown": set(), "mixed": set()}
            got, others = _stage_reads(stage, resolve, mine)
            after = programs[i + 1 :]
            if any(p not in _FILTERS for p, _ in after):  # ``echo SKILL.md | xargs cat``
                mine["unknown"] |= set().union(*(_names(w.text) for w in stage.words))
            if where == "nowhere" or any(_silent(p, args) for p, args in after):
                continue
            beside += others
            for source in got:
                left: Source | None = source
                for p, args in after:
                    left = _filtered(left, p, args) if left else None
                if left is None or where or depth or blocks:
                    mine["unknown"].add(source.file)
                else:
                    found.append(left)
            out["unknown"] |= mine["unknown"]
            out["mixed"] |= mine["mixed"]
        sources += found
        if not found and where != "nowhere" and any(s.words for s in stages):
            talks |= programs[-1][0] not in _QUIET
            numbers |= programs[-1][0] not in _QUIET | _SUMS
        program, args = programs[-1]
        if program == "cd" and len(stages) == 1 and not depth:
            to = args[-1] if args else _Word("~")
            known = here is not None and not to.expands and to.text != "-"
            here = os.path.join(here or "", os.path.expanduser(to.text)) if known else None
    return Parts(tuple(sources), frozenset(out["unknown"]), frozenset(out["mixed"]), talks, numbers, tuple(beside))


# ----- what the output shows --------------------------------------------------------------------------------------

_SAVED_RE = re.compile(r"<persisted-output>\n.*?Full output saved to: ([^\n]+)\n+Preview \([^\n]*\):\n(.*)", re.S)
_EXIT_RE = re.compile(r"Exit code \d+(?:\n|$)")
_TRUNCATED_RE = re.compile(r"\[\d+ (?:lines|characters) truncated\]")
_NO_OUTPUT = "(Bash completed with no output)"


def ran(result: str) -> bool:
    """A failed call ran, and ``result`` holds what it printed; else it was refused before it started."""
    return _EXIT_RE.match(result) is not None


@dataclass
class Output:
    """What the session got of a command's output. ``saved`` is where the rest went, when it was too long to show."""

    text: str
    cut: bool = False
    saved: str | None = None

    @classmethod
    def of(cls, result: str) -> Output:
        if m := _SAVED_RE.match(result):
            return cls(m.group(2).removesuffix("</persisted-output>").rstrip().removesuffix("\n..."), True, m.group(1))
        text = _EXIT_RE.sub("", result, count=1) if ran(result) else result
        return cls("" if text.strip() == _NO_OUTPUT else text, _TRUNCATED_RE.search(text) is not None)

    def read_back(self, text: str) -> None:
        """The session then read all of the saved output."""
        self.text, self.cut = text, False


_NO, _PART, _ALL = 0, 1, 2


def _same(shown: str, text: str, cap: int | None, width: int) -> int:
    """Is ``shown`` the line ``text``, or the start of it that ``cut`` left? ``width`` is the whole output line's."""
    if shown.rstrip() == text.rstrip():
        return _ALL
    start = shown.rstrip("\ufffd")
    return _PART if cap and start.strip() and width >= cap - 3 and text.startswith(start) else _NO


def _block(source: Source, text: Sequence[str], shown: Sequence[str], cut: bool) -> tuple[set[int], bool]:
    """The lines of a source that names its lines, if the output holds them in order."""
    wanted = list(range(1, len(text) + 1))
    for step in source.steps:
        wanted = step(wanted)
    solid = [i for i, n in enumerate(wanted) if text[n - 1].strip()]
    if not solid:
        return set(wanted), not cut  # blank lines, which the tool strips from an output's ends
    core = wanted[solid[0] : solid[-1] + 1]
    best: list[int] = []
    for start in range(len(shown)):
        run: list[int] = []
        for line, n in zip(shown[start:], core, strict=False):
            if not (how := _same(line, text[n - 1], source.cap, len(line.encode()))):
                break
            run.append(how)
        if len(run) > len(best):
            best = run
        if len(best) == len(core):
            break
    got = {n for n, how in zip(core, best, strict=False) if how == _ALL}
    if len(best) < len(core):
        return (got if cut else set()), False
    edges = set(wanted[: solid[0]]) | set(wanted[solid[-1] + 1 :])
    return got | edges, _PART not in best


def _numbered(
    sources: Sequence[Source], text: Sequence[str], others: Sequence[Sequence[str]], got: Parts, shown: Sequence[str]
) -> tuple[set[int], bool]:
    """The lines of a file's numbered sources: each output line whose number and text are the file's.

    ``others`` are the texts of the other brain files the command numbers the lines of. Two of them can have the same
    line at the same number, and then it isn't known whose it is. So could a file that is no brain file, but for one
    line that says the same in the same place, and that text is what the session got either way."""
    talks = got.talks or len(got.sources) > len(sources)
    numbers = got.numbers or len(got.sources) > len(sources)
    beside = tuple(f"{name}{mark}" for name in got.beside for mark in ":-")
    at: list[int | None] = []
    blanks: list[int] = []  # where in the output a blank line of the file is
    whole = True
    for line in shown:
        hit = None
        for source in sources:
            rest = line
            if source.renumbered:
                rest = re.sub(r"^\d+:", "", rest)
            prefixed = rest.startswith((f"{source.operand}:", f"{source.operand}-"))
            if prefixed:
                rest = rest[len(source.operand) + 1 :]
            if (m := re.match(r"(\d{1,9})[:-]", rest)) is None or not 0 < (n := int(m.group(1))) <= len(text):
                continue
            how = _same(rest[m.end() :], text[n - 1], source.cap, len(line.encode()))
            if how == _PART:
                whole, hit = False, 0
            elif how == _ALL:
                same = not prefixed and any(n <= len(o) and o[n - 1].rstrip() == text[n - 1].rstrip() for o in others)
                whole, hit = whole and not same, 0 if same else n
                if hit and not text[n - 1].strip():
                    blanks.append(len(at))
            if hit is not None:
                break
        at.append(hit or None)
        if hit is None and line.strip() and line.strip() != "--" and not line.startswith(beside):
            looks = re.match(r"\d+[:-]", line) is not None
            whole = whole and (numbers if looks else talks) and not _holds(line, text)
    if numbers:  # "12:" alone could be anything's: believe it beside the line before or after it
        for i in blanks:
            n = at[i] or 0
            if n - 1 not in at[max(i - 1, 0) : i] and n + 1 not in at[i + 1 : i + 2]:
                at[i], whole = None, False
    return {n for n in at if n}, whole


def _holds(line: str, text: Sequence[str]) -> bool:
    """A numbered line of the file is somewhere inside ``line``, after something else's output."""
    for m in re.finditer(r"\d{1,9}[:-]", line):
        n, rest = int(m.group()[:-1]), line[m.end() :].rstrip()
        if rest and 0 < n <= len(text) and rest == text[n - 1].rstrip():
            return True
    return False


def returned(got: Parts, file: str, texts: Mapping[str, Sequence[str]], output: Output) -> tuple[set[int], bool]:
    """The lines of ``file`` that ``output`` shows the session got, and whether those are all it got.

    ``texts`` holds the lines of each brain file as the run saw it, ``file``'s among them."""
    if file in got.mixed:
        return set(), False
    text = texts[file]
    mine = [s for s in got.sources if s.file == file]
    shown = output.text.split("\n")
    lines: set[int] = set()
    whole = file not in got.unknown
    for source in mine:
        if not source.numbered:
            seen, all_of_it = _block(source, text, shown, output.cut)
            lines |= seen
            whole &= all_of_it
    if numbered := [s for s in mine if s.numbered]:
        others = [texts[f] for f in {s.file for s in got.sources if s.numbered} - {file} if f in texts]
        seen, all_of_it = _numbered(numbered, text, others, got, shown)
        lines |= seen
        whole &= all_of_it and not output.cut
    return lines, whole


__all__ = ["UNKNOWN", "Output", "Parts", "Source", "parts", "ran", "returned"]
