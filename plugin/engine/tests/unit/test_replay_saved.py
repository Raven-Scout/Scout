from __future__ import annotations

import io

import pytest

from scout.replay.events import KINDS, ReplayEvent, parse_events, to_lines
from scout.replay.render import play, to_svg
from scout.replay.saved import FIELDS, SAVED_LABEL, saved

PLANTED = "zq7planted"


def _planted(n: int) -> str:
    return f"{PLANTED}{n}"


def _everywhere() -> list[ReplayEvent]:
    """Every kind of event, with a unique planted string in each field, and in fields no event has today."""
    fields = {
        "run": ["mode", "date", "label", "guess"],
        "read": ["connector", "what", "error", "n"],
        "send": ["connector", "what", "error", "n"],
        "draft": ["connector", "what", "error", "n"],
        "call": ["connector", "what", "error", "n"],
        "claim": ["tag", "text", "note", "sources"],
        "queue": ["text", "tag"],
        "item": ["change", "priority", "title"],
        "commit": ["sha", "subject", "files", "insertions", "guess"],
        "end": [*FIELDS["end"], "items", "marked"],
    }
    events, n = [], 0
    for kind, names in fields.items():
        data: dict = {}
        for name in [*names, "path", "repo", "added_later"]:
            n += 1
            data[name] = _planted(n)
        n += 1
        data["nested"] = {"x": [_planted(n)], _planted(n + 1): 1}
        n += 1
        events.append(ReplayEvent(float(n), kind, data))
    n += 1
    events.append(ReplayEvent(1.0, "end", {"items": {_planted(n): 3}, "marked": {_planted(n + 1): 2}}))
    return events


def _outputs(events: list[ReplayEvent]) -> list[str]:
    out = io.StringIO()
    play(events, seconds=0.0, out=out, color=False, width=None, sleep=lambda _: None)
    return ["\n".join(to_lines(events)), to_svg(events), out.getvalue()]


def test_no_planted_text_reaches_a_saved_replay() -> None:
    events = _everywhere()
    assert all(PLANTED in text for text in _outputs(events))  # the terminal form would show them
    kept = saved(events)
    assert {e.kind for e in kept} == set(FIELDS) and len(kept) == len(events)
    for text in _outputs(kept):
        assert PLANTED not in text


def test_every_kind_has_its_list_of_fields() -> None:
    assert set(FIELDS) == KINDS
    assert saved([ReplayEvent(1.0, "later", {"text": PLANTED})]) == []  # a kind added later stays out


def test_what_a_saved_replay_keeps() -> None:
    events = [
        ReplayEvent(0.0, "run", {"mode": "morning-consolidation", "date": "2026-12-18", "label": "your vault"}),
        ReplayEvent(1.0, "read", {"connector": "slack", "what": "C0123", "n": 2}),
        ReplayEvent(
            2.0, "send", {"connector": "github", "what": "pr merge", "error": "may not have run or may have failed"}
        ),
        ReplayEvent(3.0, "claim", {"tag": "contradicted", "text": "Cap is 5", "note": "projects/x/x", "sources": 2}),
        ReplayEvent(4.0, "queue", {"tag": "stale", "text": "Which cap?"}),
        ReplayEvent(5.0, "item", {"change": "done", "priority": "🟡", "title": "Call Sam"}),
        ReplayEvent(6.0, "commit", {"sha": "f42a4ca", "subject": "research [08:01]: x", "files": 2, "insertions": 9}),
        ReplayEvent(
            9.0,
            "end",
            {
                "status": "skipped_lock",
                "duration_s": 100,
                "reads": 3,
                "marked": {"contradicted": 1},
                "items": "no earlier list to compare",
                "guess": "some",
                "left_out": True,
                "reads_known": "some",
            },
        ),
    ]
    assert [e.data for e in saved(events)] == [
        {"mode": "morning-consolidation", "date": "2026-12-18", "label": SAVED_LABEL},
        {"connector": "slack", "n": 2},
        {"connector": "github", "error": "may not have run or may have failed"},
        {"tag": "contradicted", "sources": 2},
        {"tag": "stale"},
        {"change": "done", "priority": "🟡"},
        {"sha": "f42a4ca", "files": 2, "insertions": 9},
        {
            "status": "skipped_lock",
            "duration_s": 100.0,
            "reads": 3,
            "marked": {"contradicted": 1},
            "items": "no earlier list to compare",
            "guess": "some",
            "reads_known": "some",
            "left_out": True,
        },
    ]
    assert saved(saved(events)) == saved(events)
    lines = _outputs(saved(events))[2].splitlines()
    assert lines[0] == f" scout ▸ morning consolidation · Fri 18 Dec · {SAVED_LABEL}"
    assert next(line for line in lines if "github" in line).split() == [
        "+00:02",
        "send",
        "github",
        "may",
        "not",
        "have",
        "run",
        "or",
        "may",
        "have",
        "failed:",
    ]


@pytest.mark.parametrize(
    ("kind", "name", "value"),
    [
        ("run", "mode", "research [notes]"),
        ("run", "date", "2026-12-18 Zed"),
        ("commit", "sha", "f42a4ca Zed"),
        ("commit", "files", True),
        ("commit", "files", ["a.md"]),
        ("end", "status", "failed: Zed"),
        ("end", "status", "zed"),
        ("end", "duration_s", float("nan")),
        ("end", "reads", -1),
        ("end", "items", {"new": "Zed"}),
        ("read", "connector", "zed-private-server"),
        ("item", "priority", "Zed"),
    ],
)
def test_a_value_of_the_wrong_shape_is_left_out(kind: str, name: str, value: object) -> None:
    (event,) = saved([ReplayEvent(1.0, kind, {name: value})])
    assert "zed" not in str(event.data).lower() and event.data.get(name) in (None, {}, "unknown")


def test_a_saved_file_reads_back_the_same() -> None:
    kept = saved(_everywhere())
    assert parse_events(to_lines(kept)) == kept
