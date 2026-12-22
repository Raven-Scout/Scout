"""zsh syntax both run gates read: the redirection operators, and a glob as Python's matchers take it.

scout.kb.raw_read (the KB read gate's command judge) and scout.kb.live_run (the run escape walk) each find a
command's redirections with a regex of their own, and the two drifted: #820 taught raw_read zsh's clobbering forms
(``>!``, ``>>|``, ``>&!``, ``&>>!``) while live_run still read ``>! x cat knowledge-base/a.md`` as ``>`` with the
target ``!``, so ``x`` was the command and the read went unseen. Both now build their regex from
:data:`REDIRECT_OPS` and :data:`REDIRECT_FD`, and tests/unit/test_shell_syntax.py pins that they agree.

:func:`python_glob` is for every place a gate hands a shell glob to ``fnmatch`` or ``glob``: the shell negates a
bracket with ``^`` as well as ``!`` (``k[^x]owledge-base``), and Python only with ``!``.

No imports from scout: both modules load this at import time.
"""

from __future__ import annotations

# Every redirection operator zsh lexes, longest first so a regex alternation takes the whole operator: `>&|`
# before `>&` before `>`. `[|!]` is the clobbering form of each writer (`>|`, `>!`, `>>|`, `>&!`, `&>>!`, `>>&|`).
REDIRECT_OPS = r"<<<|<<-?|<>|&>>?[|!]?|>>?&[|!]?|>>?[|!]?|<&|<"
# The file descriptor that may sit right before an operator, at a word's start: one ASCII digit (`10>f` is the
# command `10`; an Arabic-Indic `٢>f` is the command `٢`) or zsh's named form `{fd}>f`.
REDIRECT_FD = r"(?:[0-9]|\{\w+\})"


def python_glob(pattern: str) -> str:
    """``pattern`` as ``fnmatch`` and ``glob`` must be given it to match what zsh matches, or more.

    - A bracket the shell negates by ``^`` is spelled ``[!…]`` (to Python ``[^x]`` is the set of ``^`` and ``x``).
      Only a bracket's first character is its negation, so the ``^`` in ``[a^]`` and one outside any bracket
      (literal with EXTENDED_GLOB off, as runs have it) stay as they are.
    - ``[^]`` and ``[!]`` with no ``]`` anywhere after them are zsh's "any one character"
      (``k[^]owledge-base``): ``?``.
    - A bracket holding a POSIX class (``[[:alpha:]]``, ``[^[:space:]]``) becomes ``?``. Python has no classes,
      and every caller asks "can this reach a KB name", where matching more is the safe side.

    Any other unclosed ``[`` is a plain character to Python and an error to zsh, and is left alone."""
    if "[^" not in pattern and "[!]" not in pattern and "[:" not in pattern:
        return pattern
    out: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c != "[":
            out.append(c)
            i += 1
            continue
        negated = pattern.startswith(("^", "!"), i + 1)
        first = i + 2 if negated else i + 1
        end, has_class = _bracket_end(pattern, first)
        if end < 0 and negated and pattern.startswith("]", first):
            out.append("?")
            i = first + 1
        elif end < 0:
            out.append(c)
            i += 1
        elif has_class:
            out.append("?")
            i = end + 1
        else:
            out.append("[" + ("!" if negated else "") + pattern[first : end + 1])
            i = end + 1
    return "".join(out)


def _bracket_end(pattern: str, first: int) -> tuple[int, bool]:
    """Where the bracket whose members start at ``first`` closes (-1: it doesn't), and whether it holds a POSIX
    class. A ``]`` in the first place is a member, and so is the one that ends ``[:alpha:]``."""
    j, has_class = first + pattern.startswith("]", first), False
    while j < len(pattern):
        if pattern.startswith("[:", j):
            k = pattern.find(":]", j + 2)
            if k >= 0:
                j, has_class = k + 2, True
                continue
        if pattern[j] == "]":
            return j, has_class
        j += 1
    return -1, has_class
