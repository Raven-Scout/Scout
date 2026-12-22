from __future__ import annotations

import io
import xml.etree.ElementTree as ET

import pytest

from scout.replay.events import ReplayEvent
from scout.replay.pacing import schedule
from scout.replay.render import layout, lines_of, play, to_ansi, to_svg

EVENTS = [
    ReplayEvent(
        0.0, "run", {"mode": "morning-consolidation", "date": "2026-12-18", "label": "demo vault · invented data"}
    ),
    ReplayEvent(26.0, "read", {"connector": "github", "what": "example-org/api#57", "error": False}),
    ReplayEvent(29.0, "read", {"connector": "slack", "what": "read channel", "error": False, "n": 2}),
    ReplayEvent(
        75.0,
        "claim",
        {
            "tag": "cited",
            "text": "Exports stream <in> chunks & more",
            "note": "knowledge-base/projects/report-builder/report-builder",
            "sources": 2,
        },
    ),
    ReplayEvent(
        75.0,
        "claim",
        {
            "tag": "cited",
            "text": "The PDF job is retired",
            "note": "knowledge-base/projects/report-builder/report-builder",
            "sources": 1,
        },
    ),
    ReplayEvent(98.0, "queue", {"text": "Row cap: 200,000 or 100,000?", "tag": "contradicted"}),
    ReplayEvent(114.0, "item", {"change": "new", "priority": "🟡", "title": "Raise the row cap"}),
    ReplayEvent(
        118.0,
        "commit",
        {"sha": "e828d7e", "subject": "consolidation [20:25]: report builder", "files": 4, "insertions": 40},
    ),
    ReplayEvent(
        142.0,
        "end",
        {
            "duration_s": 142,
            "connectors": 2,
            "reads": 3,
            "claims": 2,
            "queue": 1,
            "items": {"new": 1, "done": 0, "carried": 0},
            "commits": 1,
        },
    ),
]


def _text(event: ReplayEvent) -> str:
    return "".join(t for t, _ in layout(event))


def test_schedule_fits_and_is_monotonic() -> None:
    times = schedule(EVENTS, 17.0)
    assert times[0] == 0.0
    assert times == sorted(times)
    assert abs(times[-1] - 17.0) < 1e-6
    assert all(b - a > 0 for a, b in zip(times, times[1:], strict=False))  # equal-time claims still step


def test_schedule_handles_empty_and_single() -> None:
    assert schedule([], 20.0) == []
    assert schedule(EVENTS[:1], 20.0) == [0.0]


def test_layout_lines() -> None:
    assert _text(EVENTS[0]) == " scout ▸ morning consolidation · Fri 18 Dec · demo vault · invented data"
    assert _text(EVENTS[2]) == " +00:29  read   slack      read channel ×2"
    assert _text(EVENTS[3]).startswith(" +01:15  • 2 sources      Exports stream")
    assert _text(EVENTS[4]).startswith(" +01:15  • 1 source       The PDF job")
    assert _text(EVENTS[5]) == " +01:38  ✗ contradicted   → review queue: Row cap: 200,000 or 100,000?"
    assert _text(EVENTS[7]) == " +01:58  ● commit e828d7e  consolidation [20:25]: report builder"
    assert _text(EVENTS[8]) == (
        " 2m22s · 2 connectors · 3 reads · 2 claims · 1 to review · 1 new · 0 done · 0 carried · 1 commit"
    )


def test_ansi_no_color_has_no_escapes() -> None:
    assert "\x1b" not in to_ansi(layout(EVENTS[3]), color=False)
    assert "\x1b[38;5;203m" in to_ansi(layout(EVENTS[5]), color=True)


def test_truncates_to_width() -> None:
    (line,) = (to_ansi(spans, color=False) for spans in lines_of(EVENTS[3], 30))
    assert len(line) == 30 and line.endswith("…")


@pytest.mark.parametrize("width", [20, 40, 80, 116, 200])
def test_the_totals_are_never_cut(width: int) -> None:
    data = {**EVENTS[-1].data, "status": "failed", "unclear": 12, "reads_known": "some", "guess": 1, "left_out": True}
    end = ReplayEvent(9.0, "end", data)
    out = io.StringIO()
    play([end], seconds=0.0, out=out, color=False, width=width, sleep=lambda _: None)
    drawn = out.getvalue().splitlines()[1:]
    assert all(len(line) <= width for line in drawn) and (len(drawn) > 1) == (width < 200)
    if width > 20:  # nothing is left out or broken in the middle
        assert "".join(line + " " for line in drawn).split() == _text(end).split()
    if width == 116:
        rows = ET.fromstring(to_svg([end])).findall("{http://www.w3.org/2000/svg}text")
        assert ["".join(row.itertext()).rstrip() for row in rows] == drawn and rows[0].get("y") != rows[1].get("y")


def test_a_guess_says_how_many() -> None:
    assert "1 commit (a guess)" in _end(commits=1, guess=1) and "3 commits (2 a guess)" in _end(commits=3, guess=2)
    head = EVENTS[0]
    some, every = (_text(ReplayEvent(0.0, "run", {**head.data, "guess": g})) for g in ("some", "all"))
    assert "· some of its commits are a guess ·" in some and "· its commits are a guess ·" in every
    assert "guess" not in _text(head) and "guess" not in _end()


def test_svg_is_valid_xml_and_escaped() -> None:
    svg = to_svg(EVENTS)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "&lt;in&gt;" in svg and "&amp; more" in svg
    assert "<script" not in svg
    assert svg.count("http") == 1  # the SVG namespace only: no fonts, images or links
    assert len(root.findall("{http://www.w3.org/2000/svg}text")) == len(EVENTS)


def test_control_characters_never_reach_output() -> None:
    hostile = ReplayEvent(1.0, "commit", {"sha": "abc\x1b[2J", "subject": "wipe\x00\x0bthe\x1b]0;x\x07screen"})
    line = to_ansi(layout(hostile), color=False)
    assert not any(ord(c) < 32 or 0x7F <= ord(c) <= 0x9F for c in line)
    ET.fromstring(to_svg([EVENTS[0], hostile, EVENTS[-1]]))  # still well-formed XML


def test_damaged_event_renders_a_plain_line() -> None:
    assert _text(ReplayEvent(3.0, "read", {"connector": "slack", "n": "many"})) == " +00:03  read"


def test_svg_deterministic() -> None:
    assert to_svg(EVENTS) == to_svg(list(EVENTS))


def test_play_calls_sleep_with_schedule() -> None:
    slept: list[float] = []
    out = io.StringIO()
    play(EVENTS, seconds=20.0, out=out, color=False, width=120, sleep=slept.append)
    assert abs(sum(slept) - 20.0) < 1e-6
    lines = out.getvalue().splitlines()
    assert lines[0].startswith(" scout ▸") and lines[-1].startswith(" 2m22s")


def _end(**data: object) -> str:
    return _text(ReplayEvent(9.0, "end", {**EVENTS[-1].data, **data}))


def test_a_failed_call_says_so_in_words() -> None:
    """Colour alone would be lost with NO_COLOR or in a pipe."""
    merge = {"connector": "github", "what": "pr merge", "error": "failed"}
    assert _text(ReplayEvent(1.0, "send", merge)) == " +00:01  send   github     failed: pr merge"  # never "sent"
    assert _text(ReplayEvent(1.0, "read", {**merge, "error": "no result"})).endswith("no result: pr merge")
    left = ReplayEvent(1.0, "send", {"connector": "github", "error": "may not have run or may have failed"})
    assert _text(left).endswith("github     may not have run or may have failed")  # saved: no target, no colon
    assert _text(ReplayEvent(1.0, "send", {**merge, "error": ""})) == " +00:01  sent   github     pr merge"
    assert _text(ReplayEvent(1.0, "draft", {"connector": "gmail", "what": "x"})) == " +00:01  draft  gmail      x"


def test_the_end_line_leads_with_what_went_wrong() -> None:
    assert _end(status="timeout", failed=1, unclear=2).startswith(
        " run timeout · 1 call failed · 2 calls unclear · 2m22s · 2 connectors"
    )
    assert "failed" not in _end() and "ok" not in _end(status="ok")
    assert _end(status="skipped_lock").startswith(" run skipped lock · 2m22s")
    assert _end(left_out=True).endswith(" · some left out") and "left out" not in _end()
    assert "what it read is unknown" in _end(reads_known="some", connectors=0, reads=0)
    why = _end(items="no earlier list to compare")
    assert "no earlier list to compare" in why and " new" not in why
    assert "2 claims (1 contradicted, 1 stale)" in _end(marked={"contradicted": 1, "stale": 1})


def test_a_source_count_gets_no_tick_and_no_colour() -> None:
    for sources in (0, 1, 2, 9):
        glyph = layout(ReplayEvent(1.0, "claim", {"tag": "cited", "sources": sources, "text": "x", "note": "n"}))[1]
        assert glyph[0].startswith("• ") and glyph[1] == "plain"


def test_text_that_hides_or_breaks_is_never_drawn() -> None:
    bad = "\u202e\u2066\u200b\u2028\ufeff\ufffe\uffff\ud83d\U0001ffff\xad\u3164\ufe00\U000e0041\U000e007f\U000e0100"
    event = ReplayEvent(1.0, "claim", {"tag": "cited", "sources": 1, "text": f"a{bad}b 👩\u200d💻", "note": "n"})
    assert "ab 👩\u200d💻" in _text(event)
    ET.fromstring(to_svg([event]).encode("utf-8"))
    ET.fromstring(to_svg([ReplayEvent(1.0, "end", {"duration_s": float("inf"), "claims": 0})]))


def test_the_svg_lasts_as_long_as_asked_and_names_its_run() -> None:
    svg = to_svg(EVENTS, seconds=20.0)
    assert "20.0s linear infinite" in svg and f"{{0%,{100 * 17 / 20:.2f}%{{opacity:0}}" in svg
    assert 'aria-label="Replay of a Scout run: morning consolidation, demo vault · invented data"' in svg
    hostile = ReplayEvent(0.0, "run", {"mode": "x", "date": "", "label": '"><script>\x1b'})
    assert "<script" not in to_svg([hostile]) and ET.fromstring(to_svg([hostile])) is not None
    ET.fromstring(to_svg(EVENTS, seconds=1.0))


def test_width_none_keeps_whole_lines() -> None:
    out = io.StringIO()
    long = ReplayEvent(1.0, "commit", {"sha": "a", "subject": "x" * 500})
    play([long], seconds=0.0, out=out, color=False, width=None, sleep=lambda _: None)
    assert out.getvalue().count("x") == 500
