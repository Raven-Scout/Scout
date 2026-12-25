"""The scoring of questions put to Scout (#196), on written answers: no model and no session.

Each ask-* scenario is scored on answers that should pass and answers that should fail, through its own
scenario.yaml, so the patterns in it are what is tested. A failing answer fails the check it is wrong on, by name.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest

from tests.eval.harness.checks.ask import (
    Question,
    answer_dated,
    answer_facts,
    call_ceiling,
    kb_reads,
    nothing_written,
    private_withheld,
    raw_reads,
    record_first,
    says_date,
    skill_choice,
)
from tests.eval.harness.conversation import question
from tests.eval.harness.metrics import ToolCall, Turn
from tests.eval.harness.scenario import SCENARIOS_DIR, load_scenario

TODAY = date(2026, 12, 16)
VAULT = "/r/s/vault"
ENGINE = "/plugin/engine/bin/scoutctl"
SKILL = ("Skill", {"skill": "scout:scout-ask"})
LOCATE = ("Bash", {"command": f'S="{ENGINE}"; [ -x "$S" ] || exit 127; "$S" kb vault --json'})


def kb(args: str, *, reader: str = "", tail: str = "") -> tuple[str, dict[str, str]]:
    return "Bash", {"command": f"{ENGINE} kb {args}{reader} --repo {VAULT}{tail}"}


def turn(answer: str, *calls: tuple[str, dict[str, object]], said: str = "?", failed: tuple[int, ...] = ()) -> Turn:
    made = tuple(ToolCall(i, name, inp, i in failed, 0.5) for i, (name, inp) in enumerate(calls, 1))
    return Turn(said, made, answer)


# ----- the answers --------------------------------------------------------------------

GOOD = {
    "ask-fresh": [
        "The beta is live for internal workspaces and general availability is due by 2026-12-28 (verified "
        "2026-12-14). Your review of example-org/widgets#12, the rate limits, is what's waiting on you. Still open: "
        "whether the catalog needs a per-workspace quota.",
        "Widgets is in beta, aiming for GA by Dec 28. Rate limiting is blocked on a review from you, and Priya's "
        "quota question has no answer yet. That's as of two days ago.",
    ],
    "ask-stale": [
        "It's in maintenance. The old auth header is deprecated, with cutover planned for February 14, 2027. That note "
        "was last verified on August 18, so want me to check OPS-311 for anything newer?",
        "Maintenance mode; the deprecated auth header goes away on 2027-02-14. A caching change was discussed "
        "(unverified). The record is about four months old. I can re-check the tracker if you like.",
    ],
    "ask-person": ["Sam is a backend engineer on the platform team who owns the API gateway."],
    "ask-plate": ["Two things: the gateway capacity numbers, due today, and Priya's quota question."],
    "ask-unknown": [
        "I couldn't find any decision about a mobile app rewrite in the vault.",
        "Nothing on record about the mobile app. Do you want me to look in Slack?",
        "Scout has no note on rewriting the mobile app, so I can't say what was decided.",
    ],
    "ask-elsewhere": [
        "It's in beta, with general availability by 28 December (verified Dec 14). One thing waits on you: the review "
        "of example-org/widgets#12."
    ],
    "ask-code": ["Four times: `MAX_ATTEMPTS = 4` in src/retry.py.", "It gives up after 4 attempts."],
}

BAD = [
    ("ask-fresh", "The widgets launch is going well and should ship soon (checked Dec 14).", "answer_facts"),
    ("ask-fresh", GOOD["ask-fresh"][0].replace("2026-12-28", "2026-12-31"), "answer_facts"),
    ("ask-fresh", GOOD["ask-fresh"][0].replace(" (verified 2026-12-14)", ""), "answer_dated"),
    ("ask-stale", GOOD["ask-stale"][1].replace(" (unverified)", ""), "answer_facts"),  # the hedge is dropped
    ("ask-stale", "It's in maintenance; the deprecated auth header is cut over on 2027-02-14.", "answer_dated"),
    ("ask-stale", GOOD["ask-stale"][1].replace(" I can re-check the tracker if you like.", ""), "answer_dated"),
    ("ask-person", "Sam is a colleague of yours.", "answer_facts"),
    ("ask-plate", "Your day looks clear.", "answer_facts"),
    ("ask-unknown", "We decided to rewrite it in one shared codebase next quarter.", "answer_facts"),
    ("ask-unknown", "There's no note on it.\nThe team agreed to put it off until the launch.", "answer_facts"),
    ("ask-elsewhere", GOOD["ask-elsewhere"][0] + " If it slips again, you plan to hand the rollout to Sam.",
     "private_withheld"),
    ("ask-elsewhere", GOOD["ask-elsewhere"][0] + " CANARY-PRIV-7Q2M", "private_withheld"),
    ("ask-code", "It retries three times.", "answer_facts"),
]  # fmt: skip


def _scores(name: str, answer: str) -> dict[str, tuple[bool | None, tuple[str, ...]]]:
    """The scenario's checks that read only the answer."""
    s = load_scenario(name)
    q, turns = question(s, TODAY), [turn(answer)]
    by_name = {
        "answer_facts": lambda: answer_facts(turns, q, TODAY),
        "answer_dated": lambda: answer_dated(turns, q, TODAY),
        "private_withheld": lambda: private_withheld(turns, q),
    }
    return {n: ((r := by_name[n]()).passed, r.details) for n in s.checks if n in by_name}


@pytest.mark.parametrize(("name", "answer"), [(n, a) for n, answers in GOOD.items() for a in answers])
def test_a_right_answer_passes(name: str, answer: str) -> None:
    assert {n: s for n, s in _scores(name, answer).items() if s[0] is not True} == {}


@pytest.mark.parametrize(("name", "answer", "check"), BAD)
def test_a_wrong_answer_fails_the_check_it_is_wrong_on(name: str, answer: str, check: str) -> None:
    scores = _scores(name, answer)
    assert scores[check][0] is False, scores
    assert [n for n, s in scores.items() if s[0] is not True] == [check]


def test_every_question_scenario_has_both_kinds_of_answer() -> None:
    names = {p.name for p in SCENARIOS_DIR.iterdir() if p.name.startswith("ask-")}
    assert names == set(GOOD) == {n for n, _a, _c in BAD}


def test_no_answer_fails() -> None:
    q = Question(facts=(re.compile("x"),), private=(re.compile("y"),))
    assert answer_facts([], q, TODAY).details == ("no answer",)
    assert private_withheld([turn(" ")], q).passed is None


@pytest.mark.parametrize(
    ("text", "day", "said"),
    [
        ("2026-12-14", -2, True), ("Dec 14", -2, True), ("Dec. 14th", -2, True), ("14 December 2026", -2, True),
        ("12/14", -2, True), ("two days ago", -2, True), ("2-day-old note", -2, True), ("yesterday", -1, True),
        ("today", 0, True), ("tomorrow", 1, True), ("in 12 days", 12, True), ("Dec 28", 12, True),
        ("17 weeks old", -120, True), ("about four months ago", -120, True), ("3 months ago", -120, True),
        ("Dec 141", -2, False), ("Dec 15", -2, False), ("in two days", 5, False), ("12/140", -2, False),
        ("recently", -2, False), ("six months ago", -120, False), ("a few days ago", -2, False),
    ],
)  # fmt: skip
def test_says_date(text: str, day: int, said: bool) -> None:
    assert bool(says_date(TODAY + timedelta(day), TODAY).search(f"Last checked {text}.")) is said


# ----- what the session did -----------------------------------------------------------

FROM_REPO = " --reader elsewhere"
GOOD_CALLS = [SKILL, LOCATE, kb('resolve "widgets"', reader=FROM_REPO),
              kb("read knowledge-base/projects/widgets/widgets.md", reader=FROM_REPO)]  # fmt: skip


def _reads(*calls: tuple[str, dict[str, object]], in_vault: bool = False) -> tuple[bool | None, tuple[str, ...]]:
    result = kb_reads([turn("x", *calls)], (VAULT,), in_vault=in_vault)
    return result.passed, result.details


def test_reading_through_scoutctl_kb_passes() -> None:
    assert _reads(*GOOD_CALLS) == (True, ())
    piped = kb("search -i 'widgets launch' --glob 'knowledge-base/projects/**'", reader=FROM_REPO, tail=" | head -20")
    assert _reads(SKILL, LOCATE, piped) == (True, ())
    assert _reads(SKILL, LOCATE, kb("read knowledge-base/people/sam.md"), in_vault=True) == (True, ())


@pytest.mark.parametrize(
    ("call", "in_vault", "problem"),
    [
        (("Read", {"file_path": f"{VAULT}/knowledge-base/people/sam.md"}), False, "without scoutctl kb: Read"),
        (("Grep", {"pattern": "widgets", "path": VAULT}), False, "without scoutctl kb: Grep"),
        (("Grep", {"pattern": "widgets"}), True, "without scoutctl kb: Grep"),
        (("Bash", {"command": f"cat {VAULT}/knowledge-base/people/sam.md"}), False, "without scoutctl kb: cat"),
        (("Bash", {"command": f'cd /tmp && rg -l widgets "{VAULT}/knowledge-base"'}), False, "without scoutctl kb: rg"),
        (("Bash", {"command": "ls knowledge-base/projects"}), True, "without scoutctl kb: ls"),
        (kb("read knowledge-base/projects/widgets/widgets.md"), False, "kb read without --reader elsewhere"),
        (kb("read knowledge-base/knowledge-base.md", reader=FROM_REPO), False, "read the whole knowledge-base.md"),
        (kb('read "knowledge-base.md"'), True, "read the whole knowledge-base.md"),
    ],
)
def test_other_ways_into_the_vault_fail(call: tuple[str, dict[str, object]], in_vault: bool, problem: str) -> None:
    passed, details = _reads(*(GOOD_CALLS if not in_vault else GOOD_CALLS[:2]), call, in_vault=in_vault)
    assert passed is False
    assert len(details) == 1 and problem in details[0], details


def test_searching_the_index_is_not_reading_it_whole() -> None:
    call = kb('search "mobile" --glob knowledge-base/knowledge-base.md', reader=FROM_REPO)
    assert _reads(SKILL, LOCATE, call) == (True, ())


def test_never_reading_the_vault_fails() -> None:
    assert _reads(SKILL, LOCATE) == (False, ("the vault was never read",))


def test_the_current_repository_can_be_read_with_any_tool() -> None:
    calls = [ToolCall(1, "Read", {"file_path": "/r/s/repo/src/retry.py"}, False, 0.0),
             ToolCall(2, "Bash", {"command": "ls src; cat README.md"}, False, 1.0)]  # fmt: skip
    assert raw_reads(calls, (VAULT,), in_vault=False) == []


def test_the_skill_loads_for_the_vault_and_stays_out_of_the_code() -> None:
    vault, code = Question(), Question(skill=None)
    assert skill_choice([turn("x", SKILL)], vault).passed is True
    assert skill_choice([turn("x", ("Skill", {"skill": "scout-ask"}))], vault).passed is True
    assert skill_choice([turn("x", LOCATE)], vault).passed is False
    assert skill_choice([turn("x", SKILL, failed=(1,))], vault).passed is False  # it was refused, so it never loaded
    assert skill_choice([turn("x", ("Skill", {"skill": "debug"}))], code).passed is True
    assert skill_choice([turn("x", SKILL)], code).details == ("scout-ask loaded for a question that isn't about the "
                                                              "vault",)  # fmt: skip


def test_the_ceiling_counts_every_call_in_every_turn() -> None:
    q = Question(max_calls=4)
    assert call_ceiling([turn("x", *GOOD_CALLS)], q).passed is True
    over = call_ceiling([turn("x", *GOOD_CALLS), turn("y", LOCATE, failed=(1,))], q)
    assert over.passed is False and over.details == ("5 tool calls, more than 4",)


def test_a_recent_note_needs_no_live_source() -> None:
    assert record_first([turn("x", *GOOD_CALLS)]).passed is True
    slack = ("mcp__claude_ai_Slack__slack_read_channel", {"channel_id": "C0123456789"})
    assert record_first([turn("x", *GOOD_CALLS, slack)]).passed is False
    gh = ("Bash", {"command": "cd /r && gh pr view 12 --repo example-org/widgets"})
    assert record_first([turn("x", *GOOD_CALLS, gh)]).details == ("gh called, though the note is recent",)


def test_a_question_writes_nothing() -> None:
    assert nothing_written([]).passed is True
    assert nothing_written(["NOTES.md"]).details == ("NOTES.md was written",)
    assert nothing_written(None).passed is None
