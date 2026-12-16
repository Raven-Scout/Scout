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

A value the gate knows is put in, whichever form names it (``$X``, ``${X:-1}``, zsh's ``$=X``, ``${a[@]}``). One it
can't work out, where the command's text shows several words may come of it (``${X//,/ }``, ``X="$X cat"``), is read as
two it can't name, so the second, as the program, is refused.
"""

from __future__ import annotations

import functools
import re
import shlex
from collections.abc import Iterator, Mapping
from typing import Any, NamedTuple

Pair = tuple[list[str], list[str]]  # a command's words, and the same words with what quotes keep literal shielded

# How many readings one command may have: past this it is refused, as a command word with too many values is.
MAX_READINGS = 64
# How many a whole command may have, the shells nested in it included: each is judged in full, and the hook's time is
# limited.
MAX_IN_ALL = 128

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
# Those that read only the last number they are given, so a bad one before it stops nothing (GNU's nice).
_LAST_NUMBER = {"nice"}
# What may start a number for any of them (`5`, `-5`, `.5s`, `0x5`, `inf`), read loosely.
_NUMBER_START = re.compile(r"\s*[+-]?(?:[\d.]|inf|nan)", re.IGNORECASE)
# What the gate can't tell the text of: an expansion, a pattern, a brace list, or a private mark for one.
_UNREAD = re.compile("[$`*?\\[{\ue000-\ue0ff]")

# zsh's flags before a name (`$~x`, `$=x`, `${^x}`): `=` splits its value, even inside double quotes.
_FLAGS = re.compile(r"[~=^]+")
# `$NAME`, `$1` or `$@`, with zsh's subscript or modifiers (`$x[1]`, `$x:h`).
_NAMED = re.compile(r"([A-Za-z_]\w*|\d|[@*])(\[[^\]]*\]|(?::[A-Za-z]\w*)+)?")
# What `${…}` holds, past its flags: a name, every element of it (`[@]`), and what is done with it.
_HELD = re.compile(r"([A-Za-z_]\w*|\d+|[@*])(?:\[[@*]\])?(.*)", re.DOTALL)
# An operator that leaves the value as it is, and gives a word of its own for an unset one, or (`+`) for a set one.
_DEFAULTED = re.compile(r"(:{0,2}=|:?[-+?])(.*)", re.DOTALL)
# In double quotes, what may still be no word or several: `"$@"`, `"${a[@]}"`, zsh's `"${=x}"` and `"${(@s:,:)x}"`.
_SPLITS_QUOTED = re.compile(r"@|\$\{?[~^]*=|\$\{\(")
# zsh's patterns that no other shell has (`x#`, `^x`, `a~b`, under extendedglob).
_ZSH_PATTERN = re.compile(r"(?<![$#])[#^]|(?<=[^\s=:$])~")
# zsh's `<1-9>`, a pattern the tokenizer reads as two redirections.
NUMBER_GLOB = re.compile(r"<\d*-\d*>")

# A command that runs a file in this shell, which may set any variable, or that unsets by a pattern.
_SOURCES = re.compile(
    r"(?:^|[\s;&|({])(?:source|autoload|unset\s+-\w*m)\s"
    r"|(?:^|[;&|({\n]|\b(?:do|then|else|if|elif|while|until|time|builtin|command|exec|noglob|nocorrect|eval)\s|!\s|-\s)"
    r"\s*(?:[A-Za-z_]\w*=\S*\s+)*\.\s"
)
# Names whose value isn't the one assigned: the shell sets them itself, ignores what they are given, or ties them to
# another name that may be emptied in their place (zsh's PS2 and PROMPT2, CDPATH and cdpath).
_SHELLS_OWN = re.compile(
    r"_|FUNCNAME|BASH\w*|argv|ARGC|MATCH|MBEGIN|MEND|match|mbegin|mend|REPLY|reply|OPTARG|OPTIND|OPTERR|RANDOM|SRANDOM"
    r"|SECONDS|EPOCH\w*|LINENO|E?[UG]ID|USERNAME|status|pipestatus|PIPESTATUS|GROUPS|DIRSTACK|dirstack|HISTCMD|SHLVL"
    r"|PPID|PWD|OLDPWD|COPROC|COLUMNS|LINES|TTYIDLE|ERRNO|HOST\w*|MACHTYPE|OSTYPE|MAPFILE|READLINE\w*|COMP\w*|ZSH\w*"
    r"|PS[0-9]|PROMPT[0-9]?|prompt|R?PROMPT2?|RPS[0-9]|histchars|HISTCHARS"
    r"|(?:cd|f|mail|man|module_)?path|(?:CD|F|MAIL|MAN|MODULE_)?PATH|fignore|FIGNORE|psvar|PSVAR|watch|WATCH"
    r"|zsh_eval_context|signals|IFS"
)
# An argument, in any form (`$1`, `${@:2}`).
_ARGUMENT = re.compile(r"\$\{?[~=^]*(\d+|[@*])")
# An argument where a command starts (`$2 x`, `then "$@"`).
_ARGUMENT_RUN = re.compile(
    r"(?:^|[;&|\n(){}`]|(?<![\w-])(?:then|do|else|elif|if|while|until|!|builtin|command|exec|eval|time)\s)\s*"
    r"(?:[A-Za-z_]\w*=\S*\s+)*[\"']?\$\{?[~^=]*[0-9@*]"
)
# An argument kept in a variable, which may be run by its name (`b=$2; $b x`).
_ARGUMENT_KEPT = re.compile(r"=[\"']?\$\{?[~^=]*[0-9@*]")
# The builtins that put words of their own command into a variable (`printf -v x '5 cat'`, `for x in '5 cat'`).
_FILLS = r"\b(?:printf\s+-v\s*|(?:for|foreach|select)\s+|(?:read|mapfile|readarray)\b[^;&|\n]*?[\s]){name}(?!\w)"


class _TooManyError(Exception):
    """A word may be more texts, or a command more readings, than are judged."""


def whole_quoted(segment: str) -> frozenset[str]:
    """The words of ``segment`` (as the tokenizer gives them) that are one quoted span each, wherever they stand, so
    never gone from the command. What may still be none or several (:data:`_SPLITS_QUOTED`) isn't among them."""
    from scout.kb import live_run

    out: list[str] = []
    at = 0
    for a, b in live_run._quoted_spans(segment):
        inner = segment[a + 1 : b - 1]
        mark = "" if _SPLITS_QUOTED.search(inner) else _QUOTE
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
            at = _arguments_at(here, i)  # a function may have a runner's name
            if at is not None:
                out.append(_Runner(number, start + at, end, name, [], end))
            if past is None:
                break
            program = heads[k + 1] if k + 1 < len(heads) else len(here)
            out.append(_Runner(number, start + i, start + program, name, past[1], start + past[0]))
    return out, parts


def runs_a_word(words: list[str]) -> bool:
    """Whether ``words`` have a runner in them."""
    return bool(_runners(words)[0])


def runs_its_arguments(body: str) -> bool:
    """Whether a function's ``body`` (or a ``sh -c`` program) may run one of its arguments, or a program whose place
    among the words depends on them: an argument where a command starts, or beside a runner or another function."""
    from scout.kb import live_run, raw_read

    if not live_run._ANY_POSITIONAL.search(body):
        return False
    if _ARGUMENT_RUN.search(body) or (_ARGUMENT_KEPT.search(body) and live_run._COMPUTED_WORD.search(body)):
        return True
    names = {live_run._runner_name(w) for w in re.findall(r"[\w./+-]+", body)}
    others = live_run._FIND_NAMES | live_run._FD_NAMES | set(raw_read._RUNNERS) | set(live_run._STATE["functions"])
    return not names.isdisjoint(live_run._RUNS_NEXT | others)


def _arguments_at(words: list[str], i: int) -> int | None:
    """The index before the arguments of the function ``words[i]`` is, or of a shell's ``-c`` program, when it may run
    one of them (:func:`runs_its_arguments`): an empty word among them moves the rest (``f(){ $2; }; f $X 5 cat``)."""
    from scout.kb import live_run

    bodies = live_run._STATE["functions"].get(words[i])
    if bodies is not None:
        return i if any(runs_its_arguments(body) for body in bodies) else None
    if live_run._program(words[i]) not in live_run._SHELLS:
        return None
    for at in live_run._shell_programs(words[i + 1 :], live_run._program(words[i])) or []:
        if runs_its_arguments(words[i + 1 + at]):
            return i + 1 + at
    return None


def _runs_nothing(words: list[str], changed: frozenset[int], parts: int) -> bool:
    """Whether a runner in a part of ``words`` whose words were ``changed`` is given something else where it reads a
    number, so that part stops there: what the others run is judged with this part as written. Never when the
    command no longer has the ``parts`` it had, so which one changed is unsure, nor for a function named like one."""
    from scout.kb import live_run

    found, now = _runners(words)
    if now != parts:
        return False
    for runner in found:
        if runner.part not in changed or words[runner.at] in live_run._STATE["functions"]:
            continue
        numbers = _NUMBERS.get(runner.name, set())
        options = runner.options[-1:] if runner.name in _LAST_NUMBER else runner.options
        values = [value for flag, value in options if flag in numbers]
        if "" in numbers:
            values += words[runner.past - 1 : runner.past]
        if any(v is not None and not _UNREAD.search(v) and not _NUMBER_START.match(v) for v in values):
            return True
    return False


class _Piece(NamedTuple):
    """Part of a word: its text as written, whether it is an expansion that may be empty, the variable (or ``1``,
    ``@``) whose value it is, whole, if that is all it is, and the word it has of its own (``${x:-5}``)."""

    text: str
    live: bool = False
    name: str | None = None
    own: str | None = None


def _pieces(word: str) -> Iterator[_Piece]:
    """``word``'s text and expansions, in order."""
    from scout.kb import live_run

    i, at, n = 0, 0, len(word)
    while i < n:
        if word[i] not in "$`" or i + 1 == n:
            i += 1
            continue
        flags = _FLAGS.match(word, i + 1)
        start = flags.end() if flags is not None else i + 1
        name = own = None
        if word[i] == "`":
            end = word.find("`", i + 1) + 1 or n
        elif word.startswith("{", start):
            end = live_run._closing(word, start)
            inner = word[start + 1 : end - 1]
            if inner.startswith("#") and len(inner) > 1:
                i = end  # `${#x}`: a number
                continue
            held = _HELD.fullmatch(_FLAGS.sub("", inner, count=1) if _FLAGS.match(inner) else inner)
            if held is not None:
                given = _DEFAULTED.fullmatch(held[2])
                name = held[1] if not held[2] or (given is not None and given[1][-1] != "+") else None
                own = given[2] if given is not None and given[1][-1] != "?" else None
        elif word.startswith("(", start):
            end = live_run._closing(word, start)
            if word.startswith("((", start):
                i = end  # `$((n + 1))`: a number
                continue
        elif (m := _NAMED.match(word, start)) is not None:
            end, name = m.end(), m[1] if m[2] in (None, "[@]", "[*]") else None
        elif word[i + 1] in "#?$":
            i += 2  # a number
            continue
        elif word[i + 1] in "!-":
            end = i + 2
        else:
            i += 1
            continue
        if at < i:
            yield _Piece(word[at:i])
        yield _Piece(word[i:end], True, name, own)
        i = at = end
    if at < n:
        yield _Piece(word[at:])


def _named_once(name: str) -> bool:
    """Whether the command names the variable ``name`` only where it sets it, its uses aside, and sources no file: a
    loop that empties it at its end (``for …; do env -u $X …; X=; done``) does so before its next pass."""
    from scout.kb import live_run

    named = re.compile(rf"(?<![\w$])(?<!\$\{{){name}(?!\w)")
    texts = [re.sub(r"[\\'\"]", "", text) for text in live_run._STATE["texts"]]
    return not any(len(named.findall(text)) > 1 or _SOURCES.search(text) for text in texts)


def printed(body: str) -> list[str]:
    """What a substitution's ``body`` prints where the text shows it: the words its ``echo``s and ``printf``s print,
    those of commands that run one after the other together, but none piped on (``echo "6 * 2" | bc``) or only one
    of which runs (``[ -t 1 ] && echo 5 || echo 9``). Nothing for arithmetic."""
    from scout.kb import live_run

    if body.startswith("("):
        return []
    out: list[str] = []
    runs = live_run._segments_with_ops(body)
    joined = False
    for (segment, op), (_next, after) in zip(runs, [*runs[1:], ("", "")], strict=True):
        texts = [] if after in ("|", "|&") else [text.strip() for text in live_run._fed_texts(segment)]
        if texts and joined and op in (";", "\n", "&&") and segment.split()[0] not in live_run._KEYWORDS:
            texts = [f"{out.pop()} {text}" for text in texts]
        out += texts
        joined = bool(texts)
    return out


def _shown(text: str) -> str:
    """``text`` with its command substitutions as what they show they print (:func:`printed`), else gone, and
    without its arithmetic."""
    from scout.kb import live_run

    text = re.sub(r"`([^`]*)`", lambda m: " ".join(printed(m[1])[:1]), text)
    at = 0
    while (at := text.find("$(", at)) >= 0:
        end = live_run._closing(text, at + 1)
        shown = [_shown(one) for one in printed(text[at + 2 : end - 1])]
        text = text[:at] + max(shown, key=len, default="") + text[end:]
    return text


@functools.lru_cache(maxsize=256)
def _given(texts: tuple[str, ...], name: str) -> tuple[str, ...]:
    """Each word, as written, that ``texts`` may put in the variable ``name``, quoted text included (a nested shell's
    program): an assignment's value, wherever it stands, or a word of a builtin that fills it (:data:`_FILLS`)."""
    from scout.kb import live_run

    out: list[str] = []
    for text in texts:
        for m in re.finditer(rf"(?<![\w$.-]){name}(?:\[[^\]]*\])?(?:\+|::?)?=", text):
            rest = text[m.end() :]
            if text[: m.start()].endswith("${"):
                out.append(text[m.end() : live_run._closing(text, m.start() - 1) - 1])  # `${x:=5 cat}`
            elif rest.startswith("("):
                out.append(rest[1 : live_run._closing(rest, 0) - 1])
            else:
                out += [word for at, word in live_run._shell_words(rest)[:1] if at == 0]
        for m in re.finditer(_FILLS.format(name=name), text):
            for _at, word in live_run._shell_words(text[m.end() :]):
                if word in (";", "&", "|", "\n"):
                    break
                out.append(word)
    return tuple(_shown(word) for word in out)


def _spreads(text: str) -> bool:
    """Whether ``text`` (an expansion) may be several words by what the command shows: it holds a blank, or names a
    variable the command gives a value that does, itself or through another."""
    from scout.kb import live_run

    texts = tuple(live_run._STATE["texts"])
    if text.startswith(("${!", "${(")) and any(re.search(r"=\S*[\"'\\(]", t) for t in texts):
        return True  # `${!x}` and zsh's `${(P)x}` name another variable; `${(s:,:)x}` splits at what it likes
    todo = [text]
    seen: set[str] = set()
    while todo:
        value = todo.pop()
        if re.search(r"\s|\$'[^']*\\|\$\{?IFS\b", value):
            return True
        names = {*re.findall(r"[A-Za-z_]\w*", value), *_ARGUMENT.findall(value)} if "$" in value else set()
        for name in names - seen:  # each once: a value may name itself (`X="$X$Y"`, `g "$1"` in g's own body)
            seen.add(name)
            todo += _given(texts, name) if re.match(r"[A-Za-z_]", name) else _arguments(name)
            todo += _arguments("@") if name == "argv" else []
    return False


def _arguments(name: str) -> list[str]:
    """What the positional parameter ``name`` (``1``, ``@``) may hold where the command shows it: the words it gave
    ``set``, or a call of the function being read (``live_run._STATE["args"]``)."""
    from scout.kb import live_run

    out: list[str] = []
    for args, moved in live_run._STATE["args"]:
        if name in "@*":
            out.append(" ".join(args))
        elif moved:
            out += args
        else:
            out += args[int(name) - 1 : int(name)] if name != "0" else []
    return list(dict.fromkeys(out))


def _whole(text: str) -> str:
    """``text``, its blanks marked as ones that split no word."""
    return re.sub(r"\s", _BLANK, text)


def _piece_texts(piece: _Piece, sure: Mapping[str, Any]) -> list[str]:
    """What one expansion may be: its known values, nothing (unless ``sure`` says the command set it to a word), the
    word it has of its own, and, where its value isn't known, itself as written, twice where it may be several."""
    from scout.kb import live_run

    noted: Mapping[str, tuple[str, list[str]]] = live_run._STATE["words"]
    name, written = piece.name, _whole(piece.text)
    if name in live_run._PLACES and name not in noted:
        return [written]
    entry = noted.get(name) if name is not None else None
    if name is not None and (name == "argv" or not (name[0].isalpha() or name[0] == "_")):
        known: list[str] | None = _arguments("@" if name == "argv" else name) or None  # zsh's `$argv` is `$@`
    elif name == live_run._SUBST_NAME:
        known = [written, *live_run._STATE["printed"]]
    else:
        known = entry[1] if entry is not None and entry[0] in ("literal", "sourced") else None
    options = list(known) if known is not None else [written]
    if not any(re.search(r"\s", value) for value in known or []) and _spreads(
        piece.text if name is None or piece.own is None else f"${{{name}}}"
    ):
        options.append(f"{written} {written}")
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
    return options + (_texts(piece.own, sure) if piece.own is not None else [])


def _texts(word: str, sure: Mapping[str, Any]) -> list[str]:
    """The texts ``word`` may be once its expansions are put in (:func:`_piece_texts`)."""
    texts = [""]
    for piece in _pieces(word):
        options = _piece_texts(piece, sure) if piece.live else [piece.text]
        texts = list(dict.fromkeys(t + o for t in texts for o in options))
        if len(texts) > MAX_READINGS:
            raise _TooManyError
    return texts


def _word_readings(word: str, quoted: bool, sure: Mapping[str, Any]) -> list[list[str]]:
    """The other words the shell may make of ``word`` (shielded: see :data:`scout.kb.live_run._SHIELD`), those that
    move what comes after it: none, several, or one that is an option. A quoted word stays one."""
    from scout.kb import live_run, raw_read

    if not word:
        return [[]]  # an argument a call didn't give (`f(){ nice -n $1 5 x; }; f`): live_run._put_args' `''`
    if not live_run._EXPANDS.search(word):
        return []
    text = live_run._BRACED.sub("", word)
    listed = None if quoted or not live_run._BRACE_LIST.search(text) else raw_read.brace_expand(word)
    out: list[list[str]] = [[]]
    for piece in listed if listed is not None else [word]:
        texts = _texts(piece, sure)
        split = [[t] if quoted else t.split() for t in texts]
        out = [done + more for done in out for more in split]
        if len(out) > MAX_READINGS:
            raise _TooManyError
    if not quoted and (live_run._GLOB_CHARS.search(text) or _ZSH_PATTERN.search(text)):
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
                try:
                    found = _word_readings(word, words[i] in quoted, sure or {})
                except _TooManyError:
                    return None
                for one in found:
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
