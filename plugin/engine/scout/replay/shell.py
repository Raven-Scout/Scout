"""The commands a shell line ran, and whether it is certain that they did.

A replay says what a run did, so a command that is only written on the line must not read as done: one after ``||``,
in a branch, in a function that may never be called. Those come back with ``sure=False``. Text the shell never runs
(comments, single-quoted ``$(…)``, a here-document's body) gives no command at all.

This reads the shell the way a run writes it; it is not a full parser and never decides what is allowed (that is
:mod:`scout.kb.live_run`). Where it can't tell, the answer is "not sure".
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
_SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
# Programs that run the rest of their line: their options that take a value (short letters, long names).
_WRAPPERS: dict[str, tuple[str, frozenset[str]]] = {
    "timeout": ("ks", frozenset({"--signal", "--kill-after"})),
    "gtimeout": ("ks", frozenset({"--signal", "--kill-after"})),
    "nice": ("n", frozenset({"--adjustment"})),
    "env": ("uCPS", frozenset({"--unset", "--chdir", "--split-string"})),
    "command": ("", frozenset()),
    "builtin": ("", frozenset()),
    "exec": ("a", frozenset()),
    "sudo": ("ugCDhpRrTtU", frozenset({"--user", "--group", "--chdir", "--host", "--prompt"})),
    "time": ("fo", frozenset({"--format", "--output"})),
    "nohup": ("", frozenset()),
    "setsid": ("", frozenset()),
    "caffeinate": ("tw", frozenset()),
    "stdbuf": ("ioe", frozenset({"--input", "--output", "--error"})),
    "xargs": ("adEIJLnPRsS", frozenset({"--max-args", "--max-procs", "--max-lines", "--delimiter", "--arg-file"})),
}
_MAX_DEPTH = 20


@dataclass(frozen=True)
class Command:
    words: tuple[str, ...]  # the program and its arguments, seen through env, timeout, eval, bash -c …
    sure: bool  # False when only the shell knows whether it ran


class _Open(Exception):
    """A quote or a parenthesis that never closes."""


@dataclass
class _Token:
    op: str = ""  # an operator, or "" for a word
    text: str = ""
    quoted: bool = False
    inner: list[list[_Token]] = field(default_factory=list)  # the command lists substituted into the word


@dataclass
class _Chain:
    """Pipelines joined by ``&&`` and ``||``."""

    only_and: bool = True


@dataclass
class _Frame:
    kind: str
    sure: bool
    chain: _Chain = field(default_factory=_Chain)
    at: int = 0  # how many pipelines of the chain came before
    function: bool = False  # a function's body: it runs when something calls it


@dataclass
class _Found:
    words: list[_Token]
    sure: bool  # as far as the frames around it go
    chain: _Chain
    at: int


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


class _Walk:
    """One command list: which of its commands ran for certain."""

    def __init__(self, tokens: Sequence[_Token], *, ok: bool) -> None:
        self.ok = ok
        self.found: list[_Found] = []
        self.frames = [_Frame("", True)]
        self.stopped = False  # after an exit that may have ended the line
        self.function = False  # the next group is a function's body
        self.words: list[_Token] = []
        self.skipping = ""  # inside `for x in …` or `case x in`, whose words are no command
        self.after = "\n"  # the operator before the current command
        tokens = [*tokens, _Token(op="\n")]
        i = 0
        while i < len(tokens):
            token = tokens[i]
            if token.op == "(" and len(self.words) == 1 and i + 1 < len(tokens) and tokens[i + 1].op == ")":
                self.words, self.function, i = [], True, i + 2
                continue
            if token.op == "inner":
                self._add([_Token(inner=token.inner)])
            elif token.op:
                self._operator(token.op)
            else:
                self._word(token)
            i += 1

    @property
    def _top(self) -> _Frame:
        return self.frames[-1]

    def _sure(self) -> bool:
        return not self.stopped and all(f.sure for f in self.frames)

    def _push(self, kind: str) -> None:
        self.frames.append(_Frame(kind, self._top.at == 0 and not self.function, function=self.function))
        self.function = False
        self.after = "\n"

    def _pop(self, *kinds: str) -> None:
        if len(self.frames) > 1 and self._top.kind in kinds:
            self.frames.pop()

    def _add(self, words: list[_Token]) -> None:
        self.found.append(_Found(words, self._sure(), self._top.chain, self._top.at))

    def _word(self, token: _Token) -> None:
        name = "" if token.quoted else token.text
        if self.skipping == "function":
            self.skipping = ""  # its name
        elif self.skipping:
            self.words.append(token)
            if self.skipping == "case" and name == "in":
                self._add([_Token(inner=[s for w in self.words for s in w.inner])])
                self.words, self.skipping = [], ""
                self._top.sure = False
        elif self.words:
            self.words.append(token)
        elif name in ("if", "while", "until"):
            self._push(name)
        elif name in ("then", "else", "elif", "do"):
            # A loop over words that are written on the line runs at least once.
            self._top.sure = self._top.sure and name == "do" and self._top.kind == "for+"
            self._top.at = 0
        elif name in ("for", "select"):
            self._push("for")
            self.skipping = "for"
        elif name == "case":
            self._push("case")
            self.skipping = "case"
        elif name in ("fi", "done", "esac"):
            self._pop("if", "while", "until", "for", "for+", "case")
        elif name == "function":
            self.function = True
            self.skipping = "function"
        elif name == "{":
            self._push("{")
        elif name == "}":
            self._pop("{")
        elif name != "!":
            self.words.append(token)

    def _end_of_command(self) -> None:
        words, self.words = self.words, []
        if self.skipping:
            names = [w.text for w in words]
            if self.skipping == "for" and "in" in names[:2] and any(set(n) - {UNKNOWN} for n in names[2:]):
                self._top.kind = "for+"
            self.skipping = ""
            words = [_Token(inner=[s for w in words for s in w.inner])]
        if not words:
            return
        self._add(words)
        name, code = words[0].text, words[1].text if len(words) > 1 else "0"
        if name in ("exit", "return") and not any(f.function for f in self.frames):
            # An exit that certainly ran ends the line. One in a branch may have, unless it would have failed the line.
            certain = self._sure() and not self._top.at
            self.stopped = self.stopped or certain or not (self.ok and re.fullmatch(r"[1-9]\d*", code))

    def _operator(self, op: str) -> None:
        if op == "\n" and not self.words and self.after in ("&&", "||", "|", "|&"):
            return  # the line goes on
        top = self._top
        if op == ")" and top.kind == "case":
            self.words = []  # a pattern
            return
        self._end_of_command()
        if op == "(":
            self._push("(")
            return
        if op == ")":
            self._pop("(")
        elif op in ("&&", "||"):
            top.at += 1
            top.chain.only_and = top.chain.only_and and op == "&&"
        elif op not in ("|", "|&"):
            top.chain.only_and = top.chain.only_and and op != "&"  # in the background, its end is not the line's
            top.chain, top.at = _Chain(), 0
        self.after = op


def _names(words: Sequence[_Token]) -> list[str]:
    return [w.text for w in words]


def _run(tokens: Sequence[_Token], *, ok: bool, sure: bool, depth: int) -> Iterator[Command]:
    if depth > _MAX_DEPTH:
        return
    walk = _Walk(tokens, ok=ok)
    real = [f for f in walk.found if any(w.text or w.quoted for w in f.words)]
    last = real[-1].chain if real else None
    for found in walk.found:
        # `a && b` that ended well ran both; anywhere but at the end of the line, only the first is certain.
        in_chain = found.at == 0 or (ok and found.chain is last and found.chain.only_and)
        ran = sure and found.sure and in_chain
        for word in found.words:
            for inner in word.inner:
                yield from _run(inner, ok=False, sure=ran, depth=depth + 1)
        yield from _program(_names(found.words), ok=ok and len(real) == 1, sure=ran, depth=depth)


def _program(words: list[str], *, ok: bool, sure: bool, depth: int) -> Iterator[Command]:
    """The program a command ran, through the ones that only run another."""
    while words:
        if _ASSIGNMENT.match(words[0]):
            words = words[1:]
            continue
        name = words[0].rsplit("/", 1)[-1]
        if name == "eval":
            yield from _script(" ".join(words[1:]), ok=ok, sure=sure, depth=depth)
            return
        if name in _SHELLS:
            at = next((i for i, w in enumerate(words[1:-1], 1) if re.fullmatch(r"-[A-Za-z]*c", w)), 0)
            if at:
                yield from _script(words[at + 1], ok=ok, sure=sure, depth=depth)
                return
        if name not in _WRAPPERS:
            break
        rest, script = _unwrap(name, words[1:])
        if script:
            yield from _script(" ".join([script, *rest]), ok=ok, sure=sure, depth=depth)
            return
        sure = sure and name != "xargs"  # with nothing to read, xargs may run nothing
        words = rest
    if words:
        yield Command(tuple(words), sure)


def _unwrap(name: str, words: list[str]) -> tuple[list[str], str]:
    """(the command a wrapper runs, the line ``env -S`` splits)."""
    letters, long = _WRAPPERS[name]
    i, script = 0, ""
    while i < len(words) and words[i].startswith("-") and words[i] != "-":
        word, i = words[i], i + 1
        if word == "--":
            break
        if name == "command" and re.fullmatch(r"-p?[vV]", word):
            return [], ""  # it only looks the command up
        if word.startswith("--"):
            option, takes_next = word.partition("=")[0], word in long
            value = word.partition("=")[2]
        else:
            at = next((k for k, c in enumerate(word) if k and c in letters), 0)
            option, value, takes_next = "-" + word[at : at + 1], word[at + 1 :], bool(at) and at == len(word) - 1
            option = option if at else word
        if takes_next:
            value, i = " ".join(words[i : i + 1]), i + 1
        if name == "env" and option in ("-S", "--split-string"):
            script = value
    if name in ("timeout", "gtimeout"):
        i += 1  # how long
    return words[i:], script


def _script(text: str, *, ok: bool, sure: bool, depth: int) -> Iterator[Command]:
    tokens: list[_Token] = []
    try:
        _Reader(text).tokens(tokens, closing=False)
    except (_Open, RecursionError):
        # An open quote: the shell ran the commands before it at most.
        while tokens and not tokens[-1].op:
            tokens.pop()
    yield from _run(tokens, ok=ok, sure=sure, depth=depth + 1)


def commands(line: str, *, ok: bool) -> list[Command]:
    """The commands on a shell line, in order. ``ok``: the line as a whole ended without an error."""
    return list(_script(line, ok=ok, sure=True, depth=0))
