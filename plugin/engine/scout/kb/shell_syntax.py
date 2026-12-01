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
    """``pattern`` with each bracket the shell negates by ``^`` spelled ``[!…]``, which is how ``fnmatch`` and
    ``glob`` negate (to them ``[^x]`` is the set of ``^`` and ``x``). Only a bracket's first character is its
    negation, so the ``^`` in ``[a^]`` and one outside any bracket (literal with EXTENDED_GLOB off, as runs have
    it) stay as they are. An unclosed ``[`` is a plain character to both and is left alone."""
    if "[^" not in pattern:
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
        end = pattern.find("]", first + 1)  # a `]` right after the opening (or its negation) is a member
        if end < 0:
            out.append(c)
            i += 1
            continue
        out.append("[" + ("!" if negated else "") + pattern[first : end + 1])
        i = end + 1
    return "".join(out)
