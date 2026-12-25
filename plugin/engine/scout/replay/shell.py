"""The ``gh`` commands on a shell line, and which of them are certain to have run.

A replay says what a run did, so a command that is only written on the line must not read as done. The rule is small
on purpose. The line is a chain of plain commands joined by ``&&``, and the command is the last of them: then the
chain got to it if the line ended well, and the line's exit status is the command's own (:data:`ALONE`,
:data:`LAST`). When the last one also feeds a pipe, it ran, but the pipe hides how it ended (:data:`PIPED`). Every
other command on the line (after ``;`` or ``||``, in a loop, a branch, a function or a ``$(…)``) may not have run or
may have failed.

Text the shell never runs (comments, single-quoted ``$(…)``, a here-document's body) gives no command at all. This is
not a shell and never decides what is allowed (that is :mod:`scout.kb.live_run`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

UNKNOWN = "\ufffc"  # in a word: what the shell puts there at run time ($name, $(…))

_OPS = ("&>>", ";;&", "&&", "||", ";;", ";&", "|&", "&>", ";", "&", "|")
_ENDS_WORD = " \t\r\n;&|()<>"
_VARIABLE = re.compile(r"\$(?:[A-Za-z_]\w*|[0-9@*#?$!-])")
_ARITHMETIC = re.compile(r"\$?\(\((?:[^()\n]|\([^()\n]*\))*\)\)")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
# What may come before `&& gh …`: programs that neither end the shell nor change what the rest of the line means.
# ("" is a bare NAME=value.)
_PLAIN = frozenset({"", "[", "cat", "cd", "echo", "gh", "git", "ls", "mkdir", "printf", "pwd", "sleep", "test", "true"})
_KEYWORDS = frozenset({"!", "{", "if", "then", "elif", "else", "while", "until", "do"})
# Programs that run what comes after them, and ones that run a line of shell.
_WRAPPERS = frozenset(
    """
    builtin caffeinate command env exec gtimeout nice nohup setsid stdbuf sudo time timeout xargs
    """.split()
)
_SHELLS = frozenset({"bash", "dash", "eval", "sh", "zsh"})
_MAX_DEPTH = 20
# Where on its line a command is, so what the line's exit status says about it.
ALONE = "alone"  # it is the whole line: the exit status is its own
LAST = "last"  # it ends a chain: if the line ended well, so did it; if not, any of the chain may have failed
PIPED = "piped"  # it ends a chain and feeds a pipe: a line that ended well got to it, and no more
UNSURE = ""
MAX_LINE = 100_000  # characters: a longer line is not read, only searched for the word gh


@dataclass(frozen=True)
class Command:
    words: tuple[str, ...]  # gh and its arguments
    place: str = UNSURE


class _Open(Exception):
    """A quote or a parenthesis that never closes."""


@dataclass
class _Token:
    op: str = ""  # an operator, or "" for a word
    text: str = ""
    quoted: bool = False
    inner: list[list[_Token]] = field(default_factory=list)  # the command lists substituted into the word


class _Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.i = 0

    def tokens(self, into: list[_Token], *, closing: bool) -> None:
        """Read tokens into ``into``, up to the ``)`` that closes a substitution when ``closing``."""
        text, depth = self.text, 0
        heredocs: list[tuple[str, bool, bool]] = []
        while self.i < len(text):
            c = text[self.i]
            if c in " \t\r":
                self.i += 1
            elif text.startswith("\\\n", self.i):
                self.i += 2
            elif c == "\n":
                self.i += 1
                into.append(_Token(op="\n"))
                for heredoc in heredocs:
                    self._heredoc_body(into, *heredoc)
                heredocs = []
            elif c == "#":
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            elif c == "(":
                if m := _ARITHMETIC.match(text, self.i):
                    self.i = m.end()
                    into.append(_Token(text=UNKNOWN, quoted=True))
                    continue
                self.i, depth = self.i + 1, depth + 1
                into.append(_Token(op="("))
            elif c == ")":
                self.i += 1
                if closing and depth == 0:
                    return
                depth = max(0, depth - 1)
                into.append(_Token(op=")"))
            elif c in "<>" or text.startswith("&>", self.i):
                self._redirection(into, heredocs)
            elif c in ";&|":
                op = next(op for op in _OPS if text.startswith(op, self.i))
                self.i += len(op)
                into.append(_Token(op=op))
            else:
                word = self._word()
                if word.text.isdigit() and not word.quoted and self.i < len(text) and text[self.i] in "<>":
                    continue  # the 2 of 2>&1
                into.append(word)
        if closing:
            raise _Open

    def _redirection(self, into: list[_Token], heredocs: list[tuple[str, bool, bool]]) -> None:
        m = re.compile(r"[<>]\(|<<-|<<<|<<|&>>?|<>|[<>]&|>>|>\||[<>]").match(self.text, self.i)
        assert m is not None
        self.i = m.end()
        if m.group(0) in ("<(", ">("):  # process substitution: a word, and its commands run
            inner: list[_Token] = []
            self.tokens(inner, closing=True)
            into.append(_Token(text=UNKNOWN, quoted=True, inner=[inner]))
            return
        while self.i < len(self.text) and self.text[self.i] in " \t":
            self.i += 1
        target = self._word()
        if m.group(0) in ("<<", "<<-"):
            heredocs.append((target.text, m.group(0) == "<<-", target.quoted))
        elif target.inner:
            into.append(_Token(op="inner", inner=target.inner))  # the file isn't an argument; its $(…) still runs

    def _heredoc_body(self, into: list[_Token], delimiter: str, strip: bool, quoted: bool) -> None:
        lines = []
        while self.i < len(self.text):
            end = self.text.find("\n", self.i)
            end = len(self.text) if end < 0 else end
            line = self.text[self.i : end]
            if (line.lstrip("\t") if strip else line) == delimiter:
                self.i = end
                break
            lines.append(line)
            self.i = min(end + 1, len(self.text))
        if not quoted:
            word = _Token()
            _Reader("\n".join(lines))._double_quoted(word, stop="")
            if word.inner:
                into.append(_Token(op="inner", inner=word.inner))

    def _word(self) -> _Token:
        word, text = _Token(), self.text
        while self.i < len(text) and text[self.i] not in _ENDS_WORD:
            c = text[self.i]
            if c == "\\":
                if not text.startswith("\\\n", self.i):
                    word.text += text[self.i + 1 : self.i + 2]
                    word.quoted = True
                self.i += 2
            elif c == "'" or text.startswith("$'", self.i):
                self._single_quoted(word)
            elif c == '"' or text.startswith('$"', self.i):
                self.i += 1 if c == '"' else 2
                word.quoted = True
                self._double_quoted(word)
            elif c in "$`":
                self._expansion(word)
            else:
                word.text += c
                self.i += 1
                if c == "=" and text.startswith("(", self.i):  # a=(…): an array
                    self.i += 1
                    inner: list[_Token] = []
                    self.tokens(inner, closing=True)
                    word.text += UNKNOWN
                    word.inner += [sub for token in inner for sub in token.inner]
        return word

    def _single_quoted(self, word: _Token) -> None:
        ansi = self.text[self.i] == "$"
        self.i += 2 if ansi else 1
        word.quoted = True
        while self.i < len(self.text):
            c = self.text[self.i]
            if c == "'":
                self.i += 1
                return
            if ansi and c == "\\":
                self.i += 1
                c = self.text[self.i : self.i + 1]
            word.text += c
            self.i += 1
        raise _Open

    def _double_quoted(self, word: _Token, stop: str = '"') -> None:
        """Up to the closing quote (``self.i`` is after the opening one); a here-document's body has none."""
        while self.i < len(self.text):
            c = self.text[self.i]
            if c == stop:
                self.i += 1
                return
            if c == "\\" and self.text[self.i + 1 : self.i + 2] in ("$", "`", '"', "\\", "\n"):
                word.text += self.text[self.i + 1].replace("\n", "")
                self.i += 2
            elif c in "$`":
                self._expansion(word)
            else:
                word.text += c
                self.i += 1
        if stop:
            raise _Open

    def _expansion(self, word: _Token) -> None:
        text = self.text
        if text[self.i] == "`":
            end = self.i + 1
            while end < len(text) and text[end] != "`":
                end += 2 if text[end] == "\\" else 1
            if end >= len(text):
                raise _Open
            inner: list[_Token] = []
            _Reader(re.sub(r"\\([`$\\])", r"\1", text[self.i + 1 : end])).tokens(inner, closing=False)
            self.i = end + 1
            word.inner.append(inner)
        elif m := _ARITHMETIC.match(text, self.i):
            self.i = m.end()
        elif text.startswith("$(", self.i):
            self.i += 2
            inner = []
            self.tokens(inner, closing=True)
            word.inner.append(inner)
        elif text.startswith("${", self.i):
            self.i += 2
            depth, ignored = 1, _Token()
            while depth:
                if self.i >= len(text):
                    raise _Open
                c = text[self.i]
                if c in "$`" and not text.startswith("$'", self.i) and (c == "`" or text[self.i + 1 : self.i + 2]):
                    self._expansion(ignored)
                    continue
                self.i += 2 if c == "\\" else 1
                depth += (c == "{") - (c == "}")
            word.inner += ignored.inner
        elif m := _VARIABLE.match(text, self.i):
            self.i = m.end()
        else:
            word.text += "$"
            self.i += 1
            return
        word.text += UNKNOWN


def _found(tokens: Sequence[_Token], depth: int = 0) -> Iterator[tuple[tuple[str, ...], bool]]:
    """Every ``gh`` command written on the line, in order, however it is run, and whether it is one of the line's
    own (not in a ``$(…)``, nor in a script the line runs)."""
    if depth > _MAX_DEPTH:
        return
    words: list[_Token] = []
    for token in (*tokens, _Token(op=";")):
        for inner in token.inner:
            yield from _found(inner, depth + 1)
        if not token.op:
            words.append(token)
        elif token.op != "inner":
            yield from _run([w.text for w in words], depth)
            words = []


def _run(words: Sequence[str], depth: int) -> Iterator[tuple[tuple[str, ...], bool]]:
    while words and words[0] in _KEYWORDS:
        words = words[1:]
    name, words = _program(words)
    if name in _WRAPPERS:
        at = next((i for i, w in enumerate(words) if _base(w) in _SHELLS | {"gh"}), len(words))
        name, words = _program(words[at:])
    if name == "gh":
        yield tuple(words), depth == 0
    elif name in _SHELLS:
        at = (
            0
            if name == "eval"
            else next((i for i, w in enumerate(words) if re.fullmatch(r"-[A-Za-z]*c", w)), len(words))
        )
        script = " ".join(words[at + 1 :] if name == "eval" else words[at + 1 : at + 2])
        yield from _found(_read(script)[0], depth + 1)


def _base(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def _program(words: Sequence[str]) -> tuple[str, Sequence[str]]:
    """(the program's name, its words) of a simple command, after any ``NAME=value``."""
    at = next((i for i, w in enumerate(words) if not _ASSIGNMENT.match(w)), len(words))
    return (_base(words[at]) if at < len(words) else ""), words[at:]


def _last(tokens: Sequence[_Token]) -> tuple[int, str]:
    """The ``gh`` command that ends a line which is nothing but a chain of plain commands: which of the line's own it
    is (1 is the first, 0 is none), and its place."""
    chain: list[list[str]] = [[]]
    piped, after = False, ""
    words = [i for i, t in enumerate(tokens) if not t.op]
    begin, end = (words[0], words[-1] + 1) if words else (0, 0)
    if any(t.op not in ("\n", "inner") for t in (*tokens[:begin], *tokens[end:])):
        return 0, UNSURE
    for token in tokens[begin:end]:
        if token.op == "\n" and after in ("&&", "|", "|&"):
            continue  # the line goes on
        if token.op == "inner":
            continue
        if token.op in ("|", "|&"):
            piped = True
        elif token.op == "&&" and not piped:
            chain.append([])
        elif token.op:
            return 0, UNSURE
        elif not piped:
            chain[-1].append(token.text)
        after = token.op
    names = [_program(words)[0] for words in chain]
    if names[-1] != "gh" or not set(names) <= _PLAIN:
        return 0, UNSURE
    return names.count("gh"), PIPED if piped else LAST if len(chain) > 1 else ALONE


def _read(text: str) -> tuple[list[_Token], bool]:
    """(the line's tokens, whether all of it could be read)."""
    tokens: list[_Token] = []
    try:
        _Reader(text).tokens(tokens, closing=False)
    except (_Open, RecursionError):
        # An open quote: the shell ran the commands before it at most.
        while tokens and not tokens[-1].op:
            tokens.pop()
        return tokens, False
    return tokens, True


def commands(line: str) -> list[Command]:
    """The ``gh`` commands on a shell line, in order."""
    if len(line) > MAX_LINE:
        return [Command(("gh", UNKNOWN))] if re.search(r"\bgh\b", line) else []
    tokens, whole = _read(line)
    which, place = _last(tokens) if whole else (0, UNSURE)
    found = []
    for words, own in _found(tokens):
        which -= own
        found.append(Command(words, place if own and which == 0 else UNSURE))
    return found
