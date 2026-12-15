"""The words a runner is given, each way the shell may leave them.

:mod:`scout.kb.live_run` finds the program a runner (``nice``, ``env``, ``timeout``, ``xargs``, ``find -exec``…) runs by
counting past its options and their values, on the words as written. The shell counts after it has expanded them, and
then one word as written may be none (an empty ``$X``, ``$(true)``, ``"$@"`` with no arguments, a pattern that matches
nothing), another option (``-n$X`` is ``-n``, which takes the next word), or several (``X="5 cat"``, ``{5,cat}``). So
``X=; nice -n $X 5 cat n`` runs ``cat`` where the gate judged a program named ``5``.

:func:`readings` gives a command's words once more for each other way the words between a runner and its program may be
read; the walk judges every one, beside the command as written, and refuses it when any is refused. That can only
refuse more, so what keeps ordinary commands going is what it leaves out:

- a reading that stops at the runner: ``timeout $T scripts/scoutctl …`` with no ``$T`` gives timeout the duration
  ``scripts/scoutctl``, and it runs nothing (:data:`_NUMBERS`);
- an empty reading of a variable the command has surely set to a word (``U=alex; sudo -u $U …``), or of a word that is
  quoted whole (``"$T"``): that one is an empty argument, not a missing one.

A value the command doesn't show (``$UNSET``, ``$(cat f)``) is read as one word or none: that it may hold several, the
program among them, is what the gate says nothing about for any word.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator, Mapping
from typing import Any, NamedTuple

Pair = tuple[list[str], list[str]]  # a command's words, and the same words with what quotes keep literal shielded

# How many readings one command may have: past this it is refused, as a command word with too many values is.
MAX_READINGS = 64

# Stands just inside each end of a quoted span, so a word that is one such span is known once its quotes are gone; and
# for a blank inside a `${…}`, which splits no word. No real word is spelled with either.
_QUOTE = "\ue020"
_BLANK = "\ue021"

# The options (and timeout's duration, "") whose value each runner reads as a number before it runs anything: with any
# other word there it stops (checked: macOS's and GNU's nice and xargs, GNU's timeout). Not stdbuf: macOS's takes any.
_NUMBERS: dict[str, set[str]] = {
    "nice": {"-n", "--adjustment"},
    "timeout": {"", "-k", "--kill-after"},
    "xargs": {"-n", "-L", "-P", "-s", "-R", "--max-args", "--max-procs", "--max-chars"},
}
_NUMBERS["gtimeout"] = _NUMBERS["timeout"]
# What may start a number for any of them (`5`, `-5`, `.5s`, `0x5`, `inf`), read loosely.
_NUMBER_START = re.compile(r"\s*[+-]?(?:[\d.]|inf|nan)", re.IGNORECASE)
# What the gate can't tell the text of: an expansion, a pattern, a brace list, or a private mark for one.
_UNREAD = re.compile("[$`*?\\[{\ue000-\ue0ff]")

# `$NAME` with zsh's subscript or modifiers (`$x[1]`, `$x:h`), or `$` and one special character.
_NAMED = re.compile(r"([A-Za-z_]\w*)(\[[^\]]*\]|(?::[A-Za-z]\w*)+)?")
# A `${NAME…}` with a word of its own for when NAME is unset, or is set (`${x:-5}`, `${x+5}`).
_DEFAULTED = re.compile(r"\$\{[A-Za-z_]\w*:?[-=+]([^$`]*)\}")
# A command that runs a file in this shell, which may set any variable.
_SOURCES = re.compile(r"(?:^|[;&|({\n]|\b(?:do|then|else))\s*(?:\.|source|autoload)\s")
# Names whose value isn't the one assigned: bash ignores an assignment to FUNCNAME, and `$_` is the last argument.
_SHELLS_OWN = re.compile(r"_|FUNCNAME|BASH\w*|argv|MATCH|REPLY|reply")


def whole_quoted(segment: str) -> frozenset[str]:
    """The words of ``segment`` (as the tokenizer gives them) that are one quoted span each, wherever they stand, so
    never gone from the command. ``"$@"`` and ``"${a[@]}"`` aren't among them: with nothing to give, they are gone."""
    from scout.kb import live_run

    out: list[str] = []
    at = 0
    for a, b in live_run._quoted_spans(segment):
        inner = segment[a + 1 : b - 1]
        mark = "" if "@" in inner else _QUOTE
        out += [segment[at : a + 1], mark, inner, mark, segment[b - 1]]
        at = b
    if not out:
        return frozenset()
    words = live_run._tokens("".join([*out, segment[at:]]))
    whole = {w[1:-1] for w in words if len(w) > 2 and w[0] == w[-1] == _QUOTE and w.count(_QUOTE) == 2}
    return frozenset(whole - {w.replace(_QUOTE, "") for w in words if w.count(_QUOTE) != 2 or w[0] != _QUOTE})


class _Runner(NamedTuple):
    """A runner in a command's words: the part of the command it is in (0, or the number of the ``-exec`` whose command
    it starts), its index, the index of the program it runs (or the end), its name, its options and their values, and
    the index past them and the words it takes after them (``timeout``'s duration)."""

    part: int
    at: int
    program: int
    name: str
    options: list[tuple[str, str | None]]
    past: int


def _runners(words: list[str]) -> tuple[list[_Runner], int]:
    """Each runner in ``words``, those inside a ``find -exec`` or ``fd -x`` and raw_read's own (``uv run``) too, and
    how many parts the command has."""
    from scout.kb import live_run, raw_read

    out: list[_Runner] = []
    parts = 0
    todo = [(0, len(words), 0)]
    while todo:
        start, end, number = todo.pop(0)
        here = words[start:end]
        heads = live_run._command_word_indexes(here)
        for k, i in enumerate(heads):
            name = live_run._runner_name(here[i])
            if name in live_run._FIND_NAMES or name in live_run._FD_NAMES:
                finds = name in live_run._FIND_NAMES
                for j in range(i + 1, len(here)):
                    if here[j] in (live_run._FIND_EXEC if finds else live_run._FD_EXEC):
                        parts += 1
                        stop = live_run._exec_end(here, j + 1) if finds else len(here)
                        todo.append((start + j + 1, start + stop, parts))
                break
            if name in raw_read._RUNNERS:
                j = i + 1
                while j < len(here) and (here[j].startswith("-") or here[j] == "run"):
                    j += 2 if here[j] in raw_read._RUNNER_VALUES else 1
                out.append(_Runner(number, start + i, start + min(j, len(here)), name, [], start + j))
                todo.append((start + j, end, number))
                break
            past = live_run._runner_end(here, i) if name in live_run._RUNS_NEXT else None
            if past is None:
                break
            program = heads[k + 1] if k + 1 < len(heads) else len(here)
            out.append(_Runner(number, start + i, start + program, name, past[1], start + past[0]))
    return out, parts


def _runs_nothing(words: list[str], changed: frozenset[int], parts: int) -> bool:
    """Whether a runner in a part of ``words`` whose words were ``changed`` is given something else where it reads a
    number, so that part stops there: what the others run is judged with this part as written. Never when the
    command no longer has the ``parts`` it had, so which one changed is unsure."""
    found, now = _runners(words)
    if now != parts:
        return False
    for runner in found:
        if runner.part not in changed:
            continue
        numbers = _NUMBERS.get(runner.name, set())
        values = [value for flag, value in runner.options if flag in numbers]
        if "" in numbers:
            values += words[runner.past - 1 : runner.past]
        if any(v is not None and not _UNREAD.search(v) and not _NUMBER_START.match(v) for v in values):
            return True
    return False


def _pieces(word: str) -> Iterator[tuple[str, bool, str | None, str | None]]:
    """``word``'s text and expansions, in order: the text as written, whether it is an expansion that may be empty,
    the variable it is when it is only that (``$x``, ``${x}``), and the word it has for an unset one (``${x:-5}``)."""
    from scout.kb import live_run

    i, at, n = 0, 0, len(word)
    while i < n:
        if word[i] not in "$`" or i + 1 == n:
            i += 1
            continue
        name = default = None
        if word[i] == "`":
            end = word.find("`", i + 1) + 1 or n
        elif word[i + 1] == "{":
            end = live_run._closing(word, i + 1)
            inner = word[i + 2 : end - 1]
            name = inner if live_run._PLAIN_NAME.fullmatch(inner) else None
            own = _DEFAULTED.fullmatch(word[i:end])
            default = own[1] if own is not None else None
            if inner.startswith("#") and len(inner) > 1:
                i = end  # `${#x}`: a number
                continue
        elif word[i + 1] == "(":
            end = live_run._closing(word, i + 1)
            if word.startswith("((", i + 1):
                i = end  # `$((n + 1))`: a number
                continue
        elif (m := _NAMED.match(word, i + 1)) is not None:
            end, name = m.end(), m[1] if m[2] is None else None
        elif word[i + 1] in "#?$":
            i += 2  # a number
            continue
        elif word[i + 1] in "@*!-" or word[i + 1].isdigit():
            end = i + 2
        else:
            i += 1
            continue
        if at < i:
            yield word[at:i], False, None, None
        yield word[i:end], True, name, default
        i = at = end
    if at < n:
        yield word[at:], False, None, None


def _named_once(name: str) -> bool:
    """Whether the command names the variable ``name`` only where it sets it, its uses aside, and sources no file: a
    loop that empties it at its end (``for …; do env -u $X …; X=; done``) does so before its next pass."""
    from scout.kb import live_run

    named = re.compile(rf"(?<![\w$])(?<!\$\{{){name}(?!\w)")
    texts = [re.sub(r"[\\'\"]", "", text) for text in live_run._STATE["texts"]]
    return not any(len(named.findall(text)) > 1 or _SOURCES.search(text) for text in texts)


def _texts(word: str, sure: Mapping[str, Any]) -> list[str]:
    """The texts ``word`` may be once its expansions are put in: each one's known values, nothing (unless ``sure``
    says the command set it to a word), and, where its value isn't known, the expansion as written."""
    from scout.kb import live_run

    noted: Mapping[str, tuple[str, list[str]]] = live_run._STATE["words"]
    texts = [""]
    for text, live, name, default in _pieces(word):
        if not live or (name in live_run._PLACES and name not in noted):
            options = [text.replace(" ", _BLANK) if live else text]
        else:
            entry = noted.get(name) if name is not None else None
            known = entry[1] if entry is not None and entry[0] in ("literal", "sourced") else None
            options = list(known) if known is not None else [text.replace(" ", _BLANK)]
            set_for_sure = (
                entry is not None
                and known
                and name is not None
                and sure.get(name) is entry
                and "IFS" not in noted  # `X=5; IFS=5`: `-n$X` is `-n`
                and _SHELLS_OWN.fullmatch(name) is None
                and all(value.strip() for value in known)
                and _named_once(name)
            )
            options += [] if set_for_sure else [""]
            options += [default] if default is not None else []
        texts = list(dict.fromkeys(t + o for t in texts for o in options))
        if len(texts) > MAX_READINGS:
            return texts
    return texts


def _word_readings(word: str, quoted: bool, sure: Mapping[str, Any]) -> list[list[str]]:
    """The other words the shell may make of ``word`` (shielded: see :data:`scout.kb.live_run._SHIELD`), those that
    move what comes after it: none, several, or one that is an option. A quoted word stays one."""
    from scout.kb import live_run, raw_read

    if not word:
        return [[]]  # an argument a call didn't give (`f(){ nice -n $1 5 x; }; f`): live_run._put_args' `''`
    if not re.search(r"[$`*?\[{]", word):
        return []
    text = live_run._BRACED.sub("", word)
    listed = None if quoted or not live_run._BRACE_LIST.search(text) else raw_read.brace_expand(word)
    out: list[list[str]] = [[]]
    for piece in listed if listed is not None else [word]:
        texts = _texts(piece, sure)
        split = [[t] if quoted else t.split() for t in texts]
        out = [done + more for done in out for more in split]
        if len(out) > MAX_READINGS:
            break
    if not quoted and live_run._GLOB_CHARS.search(text):
        out.append([])  # zsh's `x*(N)`, bash's nullglob: nothing matches
    option = word.startswith("-")
    kept: list[list[str]] = []
    for one in out:
        one = [w.replace(_BLANK, " ") for w in one]
        if one != [word] and one not in kept and (option or len(one) != 1 or one[0].startswith("-")):
            kept.append(one)
    return kept


def readings(
    words: list[str], literal: list[str], *, quoted: frozenset[str] = frozenset(), sure: Mapping[str, Any] | None = None
) -> list[Pair] | None:
    """Every other way ``words`` (``literal``: the same, shielded) may be read once the shell has expanded the words
    between a runner and its program, but for those that run nothing; None when there are too many to judge.
    ``quoted``: the words that are never gone (:func:`whole_quoted`). ``sure``: the variables the command has surely
    set by now, each as the walk noted it (``live_run._STATE["sure"]``)."""
    from scout.kb import live_run

    if len(literal) != len(words):
        literal = words
    seen = {tuple(literal)}
    out: list[Pair] = []
    parts = _runners(words)[1]
    todo: list[tuple[list[str], list[str], frozenset[int]]] = [(words, literal, frozenset())]
    while todo:
        words, literal, changed = todo.pop()
        for runner in _runners(words)[0]:
            i = runner.at + 1
            while i < runner.program:
                past = live_run._past_word(words, i)  # `${x:- }` is two words to the tokenizer
                word = " ".join(literal[i:past])
                for one in _word_readings(word, words[i] in quoted, sure or {}):
                    shielded = [*literal[:i], *one, *literal[past:]]
                    if tuple(shielded) in seen:
                        continue
                    if len(seen) > MAX_READINGS:
                        return None
                    seen.add(tuple(shielded))
                    pair = ([*words[:i], *map(live_run._unshield, one), *words[past:]], shielded)
                    todo.append((*pair, changed | {runner.part}))
                    if not _runs_nothing(pair[0], changed | {runner.part}, parts):
                        out.append(pair)
                i = past
    return out


def as_text(words: list[str], literal: list[str]) -> str:
    """``words`` as a command's text, for the gate's text check (:mod:`scout.kb.raw_read`): what quotes kept literal
    stays so, and a pattern stays one."""
    from scout.kb import live_run

    return " ".join(
        live_run._arg_text(w) if w == shielded else shlex.quote(w) for w, shielded in zip(words, literal, strict=True)
    )
