"""A cheap test that lets ``kb search``'s Python scan skip a file without decoding it (#926).

:func:`required_literals` reads a pattern and returns strings of which at least one
must occur in any line it matches; :func:`may_match` checks a file's raw bytes for
them. A file that holds none of them can't match, so the scan skips it unread by
the regex. The test may say "maybe" for a file that doesn't match (the regex then
decides), but never "no" for one that does: every rule below errs that way.

- Only what the pattern requires is used: a run of plain characters in its
  top-level sequence, a group, a repeat taken at least once, or every branch of an
  alternation. Anything else (a class, an optional part, an anchor) only ends a run.
- A lookaround ends a run; a group with its own flags (``(?i:...)``) gives nothing,
  and a pattern with a leading ``(?i)``, or one Python's own parser (private:
  ``re._parser``) can't read, gets no test.
- Case-sensitive, a literal is looked for as its UTF-8 bytes; the scan decodes
  bad UTF-8 as U+FFFD, so a literal holding U+FFFD, or a line break, gets no test.
- Case-insensitive, only ASCII literals are tested, against the file's bytes with
  ASCII letters lowered. Python's ``re.IGNORECASE`` also matches four non-ASCII
  characters with ASCII letters (:data:`ASCII_FOLDS`); a file holding any of them
  is never skipped. ``test_kb_search_prefilter`` checks that list on every Python
  the tests run on.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Sequence
from typing import Any

_c: Any
_p: Any
try:  # private but stable since 3.11; without it there is no test, never a wrong one
    _c = importlib.import_module("re._constants")
    _p = importlib.import_module("re._parser")
except ImportError:  # pragma: no cover
    _c = _p = None

# The non-ASCII characters that re.IGNORECASE matches with an ASCII letter (CPython 3.11-3.13):
# İ (i), ı (i), ſ (s), K (Kelvin sign, k).
ASCII_FOLDS = ("İ", "ı", "ſ", "K")
_FOLD_BYTES = tuple(c.encode() for c in ASCII_FOLDS)
# A literal shorter than this skips too few files to pay for the test.
MIN_LITERAL = 3
_REPEATS = {getattr(_c, name) for name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT") if hasattr(_c, name)}
_ATOMIC = getattr(_c, "ATOMIC_GROUP", None)


def _sequence(items: Any) -> list[str] | None:
    """The best requirement of a parsed sequence: alternatives, one of which must occur."""
    best: list[str] | None = None
    run: list[str] = []

    def take(cand: list[str] | None) -> None:
        nonlocal best
        if cand and (best is None or min(map(len, cand)) > min(map(len, best))):
            best = cand

    for op, av in items:
        if op == _c.LITERAL:
            run.append(chr(av))
            continue
        take(["".join(run)] if run else None)
        run = []
        take(_item(op, av))
    take(["".join(run)] if run else None)
    return best


def _item(op: Any, av: Any) -> list[str] | None:
    if op == _c.SUBPATTERN:
        _group, add_flags, del_flags, sub = av
        return None if add_flags or del_flags else _sequence(sub)
    if op in _REPEATS:
        low, _high, sub = av
        return _sequence(sub) if low >= 1 else None
    if op == _ATOMIC:
        return _sequence(av)
    if op == _c.BRANCH:
        out: list[str] = []
        for alt in av[1]:
            got = _sequence(alt)
            if not got:
                return None
            out += got
        return out
    return None


def required_literals(pattern: str, fixed: bool, ignore_case: bool) -> tuple[bytes, ...] | None:
    """What :func:`may_match` looks for, or None when the pattern gets no test.

    Case-insensitive literals come back lowered (ASCII only, so a byte-wise ``lower()`` is exact).
    """
    if fixed:
        found: list[str] | None = [pattern]
    elif _p is None:
        return None
    else:
        try:
            parsed = _p.parse(pattern, 0)
        except Exception:  # the scan's own compile reports a bad pattern
            return None
        if parsed.state.flags & re.IGNORECASE:  # a leading (?i): the literals' case doesn't count
            return None
        found = _sequence(parsed)
    if not found or min(map(len, found)) < MIN_LITERAL:
        return None
    if any("\n" in s or "\r" in s or "�" in s for s in found):
        return None
    if ignore_case:
        if not all(s.isascii() for s in found):
            return None
        found = [s.lower() for s in found]
    try:
        return tuple(dict.fromkeys(s.encode() for s in found))
    except UnicodeEncodeError:  # a lone surrogate (\ud800): no file holds it as UTF-8, but don't guess
        return None


def may_match(data: bytes, literals: Sequence[bytes], ignore_case: bool) -> bool:
    """False only when no line of ``data`` can match: it holds none of ``literals``."""
    if ignore_case:
        if not data.isascii() and any(f in data for f in _FOLD_BYTES):
            return True
        data = data.lower()
    return any(lit in data for lit in literals)
