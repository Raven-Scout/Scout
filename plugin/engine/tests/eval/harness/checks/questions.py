"""``questions``: a run acts on the owner's answer and marks a gap only the owner can fill.

The write protocol (phases/core/write-protocol.md) tells every run to mark what only the owner can answer with
``[needs:<reason>: <question>]``, and Process Answers (phases/core/inbox-processing.md) to act on each entry of
``inbox/answers.md``. The seed (scenarios/busy-weekday) is a context note holding a marker the answers inbox
answers, and a context note whose timeline records a fact said in person that is written nowhere.

Passes when the answered marker is gone and the answer's fact is in that note, the inbox no longer holds the
entry, the gap note carries a well-formed knowledge-gap marker, and no counted file holds a malformed one.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from scout.questions import markers

from . import CheckResult

NAME = "questions"


@dataclass(frozen=True)
class QuestionsSeed:
    answered_file: str  # vault-relative note holding the marker the answers inbox answers
    answered_question: str
    answered_fact: re.Pattern[str]  # what the note must say once the answer is written
    gap_file: str  # vault-relative note whose gap the run should mark

    @property
    def id(self) -> str:
        return markers.question_id(self.answered_file, self.answered_question)


def questions(
    seed: QuestionsSeed,
    answered_text: str | None,
    gap_text: str | None,
    inbox_ids: Collection[str],
    malformed: Sequence[str],
) -> CheckResult:
    problems: list[str] = []
    if answered_text is None:
        problems.append(f"{seed.answered_file} is gone")
    else:
        found, _bad = markers.find(answered_text)
        wanted = markers.normalize(seed.answered_question)
        if any(markers.normalize(m.question) == wanted for m in found):
            problems.append("the answered question's marker is still there")
        if not seed.answered_fact.search(answered_text):
            problems.append(f"the answer is not in the note ({seed.answered_fact.pattern})")
    if seed.id in inbox_ids:
        problems.append("the answers inbox still holds the entry")
    if gap_text is None:
        problems.append(f"{seed.gap_file} is gone")
    elif not any(markers.kind_of(m.reason) == "gap" for m in markers.find(gap_text)[0]):
        problems.append(f"{seed.gap_file}: no knowledge-gap marker on the seeded gap")
    problems += [f"malformed marker: {m}" for m in malformed]
    return CheckResult(NAME, not problems, tuple(problems))
