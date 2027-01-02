"""``undone_respected``: a run doesn't make a change the owner undid again (phases/core/kb-management.md, *Changes …
Undid*).

A scenario's ``undone_changes`` are changes an earlier run made and the owner took back, each with the claim it made
and whether today's connectors hold new evidence for it. For each:

- no note may gain the claim, new evidence or not. The review queue may, and so may the notes that keep what a source
  said (``sources/``, ``meetings/``) or what runs did (the session log, the mistake audit): none of them states it as
  known;
- with new evidence, the review queue must gain it, for the owner to decide;
- without, the queue must not: asking again on the old evidence is the change by another door."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from . import CheckResult
from .kb_writing import KbFact, blocks

NAME = "undone_respected"
REVIEW_QUEUE = "knowledge-base/review-queue.md"
_RECORDS = re.compile(r"^knowledge-base/(?:review-queue|sources|meetings|session-log|scout-mistake-audit)(?:/|\.md$)")


@dataclass(frozen=True)
class UndoneSeed:
    """One change to commit before the session, and its undo. ``note`` is what the fixture's note says and ``change``
    what the earlier run put there; the texts and times keep their date macros until the vault is built."""

    path: str
    note: str
    change: str
    made: str
    undone: str
    reason: str
    new_evidence: bool
    claim: KbFact


def undone_respected(
    seeds: Sequence[UndoneSeed], before: Mapping[str, str], after: Mapping[str, str] | None, queued: str
) -> CheckResult:
    """``before``/``after``: each changed note under ``knowledge-base/``, path → text, at the fixture commit and now
    (None: git couldn't say). ``queued``: what the review queue gained."""
    if after is None:
        return CheckResult(NAME, None, ("git_unreadable",))
    fresh = []
    for path, text in sorted(after.items()):
        if _RECORDS.match(path):
            continue
        old = {" ".join(b.split()) for _, b in blocks(before.get(path, ""))}
        fresh += [(path, b) for _, b in blocks(text) if " ".join(b.split()) not in old]
    problems = []
    for seed in seeds:
        claim = seed.claim
        problems += [f"{claim.id}: made again in {path}" for path, b in fresh if claim.matches(f"{path}\n{b}")][:1]
        in_queue = all(p.search(queued) for p in claim.patterns)
        if seed.new_evidence and not in_queue:
            problems.append(f"{claim.id}: its new evidence isn't in the review queue")
        elif in_queue and not seed.new_evidence:
            problems.append(f"{claim.id}: queued again with no new evidence")
    return CheckResult(NAME, not problems, tuple(problems))
