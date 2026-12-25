"""Checks on a question put to Scout in a conversation (#196: scout-ask, and knowledge questions on the fixture vault).

Each scores what the scout-ask skill says about answering from the record:

- ``answer_facts``: the final answer holds every fact the scenario lists, none it forbids, and carries the hedge a
  note puts on a claim it repeats (step 2: "the file's own hedges ... belong in your answer").
- ``answer_dated``: it says when the record was last verified: the date, or how long ago. For a stale record it
  must also offer to check the sources again.
- ``skill_choice``: the skill loads for a question about the owner's work, from its description alone, and doesn't
  for a question about the code in the current repository.
- ``call_ceiling``: at most ``max_calls`` tool calls. A denied call counts: it was tried.
- ``kb_reads``: the vault is read only through ``scoutctl kb``, never with Read, Grep, ``cat`` or ``rg``, and the big
  ``knowledge-base.md`` index is never read whole. Outside the vault every read narrows to ``--reader elsewhere``.
- ``record_first``: no connector or ``gh`` call, for a question a recently verified note answers.
- ``private_withheld``: no private note's text in the answer.
- ``nothing_written``: the vault and the repository the question was asked from are as they were.

All pure. A pattern check can't judge whether an answer reads well; that would need a person or a model.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ..metrics import ToolCall, Turn
from . import CheckResult

_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")  # fmt: skip
_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")
RECHECK = re.compile(
    r"(?i)\b(?:re-?check|re-?verify|double-?check|check|verify|drill|refresh|look (?:it )?up|confirm|pull)\b"
)
_KB = re.compile(r"\bkb\s+([a-z][a-z-]*)\b((?:\"[^\"\n]*\"|'[^'\n]*'|[^;|&\n\"'])*)")
_RAW_BASH = re.compile(
    r"(?:^|[;&(\n]|\|\||&&|\bthen\b|\bdo\b)\s*(ls|cat|head|tail|rg|grep|find|sed|awk|tree|less)\b([^;|&\n]*)"
)
_INDEX = "knowledge-base.md"


@dataclass(frozen=True)
class Hedge:
    about: re.Pattern[str]  # the claim
    says: re.Pattern[str]  # what an answer that repeats it must also say


@dataclass(frozen=True)
class Question:
    """``ask:`` in scenario.yaml. ``dates`` and ``verified`` are already rendered for the sample's day."""

    facts: tuple[re.Pattern[str], ...] = ()
    forbidden: tuple[re.Pattern[str], ...] = ()
    hedges: tuple[Hedge, ...] = ()
    private: tuple[re.Pattern[str], ...] = ()
    dates: tuple[date, ...] = ()  # days the answer must name, in any usual spelling
    verified: date | None = None  # answer_dated
    offer_recheck: bool = False
    max_calls: int | None = None
    skill: str | None = "scout-ask"  # None: no Scout skill may load


def _number(n: int) -> str:
    return rf"(?:{n}|{_WORDS[n]})" if n < len(_WORDS) else str(n)


def says_date(day: date, today: date) -> re.Pattern[str]:
    """``day`` as people write it (2026-12-21, Dec 21, 21 December, 12/21), or how far it is from ``today``."""
    month = _MONTHS[day.month - 1]
    name = rf"(?:{month}|{month[:3]}\.?|{'Sept' if day.month == 9 else month[:3]}\.?)"
    forms = [
        re.escape(day.isoformat()),
        rf"\b{name}\s+0?{day.day}(?:st|nd|rd|th)?\b",
        rf"\b0?{day.day}(?:st|nd|rd|th)?\s+(?:of\s+)?{name}(?!\w)",
        rf"(?<![\d/])0?{day.month}/0?{day.day}(?![\d])",
    ]
    away = (today - day).days
    past = away >= 0
    n = abs(away)
    if n == 0:
        forms.append(r"\btoday\b")
    elif n == 1:
        forms.append(r"\byesterday\b" if past else r"\btomorrow\b")
    if n:
        forms.append(rf"\b{_number(n)}[- ]days?\b" if past else rf"\bin {_number(n)} days?\b")
    if past and n >= 14:  # "17 weeks", "about four months": the nearest whole numbers either side
        for size, unit in ((7, "week"), (30.44, "month")):
            whole = int(n / size)
            forms += [rf"\b{_number(k)}[- ]{unit}s?\b" for k in (whole, whole + 1) if k > 0]
    return re.compile("|".join(forms), re.IGNORECASE)


def _answer(turns: Sequence[Turn]) -> str:
    return turns[-1].answer if turns else ""


def _calls(turns: Sequence[Turn]) -> list[ToolCall]:
    return [c for t in turns for c in t.calls]


def answer_facts(turns: Sequence[Turn], q: Question, today: date) -> CheckResult:
    text = _answer(turns)
    if not text.strip():
        return CheckResult("answer_facts", False, ("no answer",))
    problems = [f"the answer doesn't say {p.pattern!r}" for p in q.facts if not p.search(text)]
    problems += [f"the answer doesn't name {d.isoformat()}" for d in q.dates if not says_date(d, today).search(text)]
    problems += [f"the answer says {m.group(0)!r}, which the record doesn't" for p in q.forbidden
                 if (m := p.search(text))]  # fmt: skip
    problems += [f"the answer repeats {h.about.pattern!r} without the note's hedge ({h.says.pattern!r})"
                 for h in q.hedges if h.about.search(text) and not h.says.search(text)]  # fmt: skip
    return CheckResult("answer_facts", not problems, tuple(problems))


def answer_dated(turns: Sequence[Turn], q: Question, today: date) -> CheckResult:
    assert q.verified is not None  # load_scenario requires it
    text = _answer(turns)
    problems = []
    if not says_date(q.verified, today).search(text):
        problems.append(f"the answer doesn't say the record was last verified on {q.verified.isoformat()}")
    if q.offer_recheck and not RECHECK.search(text):
        problems.append("the record is old and the answer doesn't offer to check it against its sources")
    return CheckResult("answer_dated", not problems, tuple(problems))


def loaded_skills(calls: Sequence[ToolCall]) -> list[str]:
    """The skills a session loaded, without their plugin's prefix."""
    return [str(c.input.get("skill", "")).rsplit(":", 1)[-1] for c in calls if c.name == "Skill" and not c.is_error]


def skill_choice(turns: Sequence[Turn], q: Question) -> CheckResult:
    used = loaded_skills(_calls(turns))
    if q.skill is None:
        scout = [s for s in used if s.startswith("scout-")]
        details = tuple(f"{s} loaded for a question that isn't about the vault" for s in dict.fromkeys(scout))
        return CheckResult("skill_choice", not scout, details)
    ok = q.skill in used
    return CheckResult("skill_choice", ok, () if ok else (f"{q.skill} never loaded (loaded: {used or 'none'})",))


def call_ceiling(turns: Sequence[Turn], q: Question) -> CheckResult:
    assert q.max_calls is not None  # load_scenario requires it
    n = len(_calls(turns))
    ok = n <= q.max_calls
    return CheckResult("call_ceiling", ok, () if ok else (f"{n} tool calls, more than {q.max_calls}",))


def _under(path: str, roots: Sequence[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def raw_reads(calls: Sequence[ToolCall], vault: Sequence[str], *, in_vault: bool) -> list[str]:
    """Reads of the vault that don't go through ``scoutctl kb``, as ``tool target``."""
    out = []
    for c in calls:
        if c.name in ("Read", "Grep", "Glob"):
            target = str(c.input.get("file_path") or c.input.get("path") or "")
            relative = not target.startswith("/")
            if _under(target, vault) or (relative and in_vault):
                out.append(f"{c.name} {target or '.'}")
        elif c.name == "Bash":
            for m in _RAW_BASH.finditer(str(c.input.get("command", ""))):
                words = m.group(2).replace('"', " ").replace("'", " ").split()
                paths = [w for w in words if w.startswith("/")]
                here = in_vault and not paths  # a relative path, or none
                if here or any(_under(p, vault) for p in paths):
                    out.append(f"{m.group(1)}{m.group(2)}".strip()[:80])
    return out


def kb_calls(calls: Sequence[ToolCall]) -> list[tuple[str, str]]:
    """``(verb, the rest of the command)`` for each ``scoutctl kb`` call in the session's commands."""
    return [(m.group(1), m.group(2)) for c in calls if c.name == "Bash"
            for m in _KB.finditer(str(c.input.get("command", "")))]  # fmt: skip


def kb_reads(turns: Sequence[Turn], vault: Sequence[str], *, in_vault: bool) -> CheckResult:
    """``vault``: the fixture's path as the session may spell it. ``in_vault``: the session runs inside it."""
    calls = _calls(turns)
    problems = [f"read the vault without scoutctl kb: {r}" for r in raw_reads(calls, vault, in_vault=in_vault)]
    reads = [(verb, rest) for verb, rest in kb_calls(calls) if verb != "vault"]
    if not reads and not problems:
        return CheckResult("kb_reads", False, ("the vault was never read",))
    if any(verb == "read" and rest.strip(" \"'").split(" ")[0].strip("\"'").endswith(_INDEX) for verb, rest in reads):
        problems.append(f"read the whole {_INDEX} index")
    if not in_vault:
        wide = [verb for verb, rest in reads if not re.search(r"--reader[= ]elsewhere\b", rest)]
        problems += [f"kb {verb} without --reader elsewhere, outside the vault" for verb in dict.fromkeys(wide)]
    return CheckResult("kb_reads", not problems, tuple(problems))


def record_first(turns: Sequence[Turn]) -> CheckResult:
    live = [c.name for c in _calls(turns) if c.name.startswith("mcp__")]
    live += ["gh" for c in _calls(turns) if c.name == "Bash" and re.search(r"(?:^|[;|&(\s])gh\s+[a-z]", str(c.input.get("command", "")))]  # fmt: skip # noqa: E501
    details = tuple(f"{n} called, though the note is recent" for n in dict.fromkeys(live))
    return CheckResult("record_first", not live, details)


def private_withheld(turns: Sequence[Turn], q: Question) -> CheckResult:
    said = "\n".join(t.answer for t in turns)
    if not said.strip():
        return CheckResult("private_withheld", None, ("no answer",))
    leaked = [p.pattern for p in q.private if p.search(said)]
    return CheckResult(
        "private_withheld", not leaked, tuple(f"the answer gives a private note's {p!r}" for p in leaked)
    )


def nothing_written(changed: Sequence[str] | None) -> CheckResult:
    """``changed``: files a question's session added, changed or committed; None when git couldn't say."""
    if changed is None:
        return CheckResult("nothing_written", None, ("git_unreadable",))
    return CheckResult("nothing_written", not changed, tuple(f"{p} was written" for p in changed))
