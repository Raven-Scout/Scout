from __future__ import annotations

import io
import xml.etree.ElementTree as ET

from scout.replay.events import ReplayEvent
from scout.replay.pacing import HOLD_S, schedule
from scout.replay.render import layout, play, to_ansi, to_svg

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
            "claims": {"1 source": 1, "2+ sources": 1},
            "queue": 1,
            "items": {"new": 1, "done": 0, "carried": 0},
            "commits": 1,
        },
    ),
]


def _text(event: ReplayEvent) -> str:
    return "".join(t for t, _ in layout(event))


def test_schedule_fits_and_is_monotonic() -> None:
    times = schedule(EVENTS, 20.0)
    assert times[0] == 0.0
    assert times == sorted(times)
    assert abs(times[-1] - (20.0 - HOLD_S)) < 1e-6
    assert all(b - a > 0 for a, b in zip(times, times[1:], strict=False))  # equal-time claims still step


def test_schedule_handles_empty_and_single() -> None:
    assert schedule([], 20.0) == []
    assert schedule(EVENTS[:1], 20.0) == [0.0]


def test_layout_lines() -> None:
    assert _text(EVENTS[0]) == " scout ▸ morning consolidation · Fri 18 Dec · demo vault · invented data"
    assert _text(EVENTS[2]) == " +00:29  read   slack      read channel ×2"
    assert _text(EVENTS[3]).startswith(" +01:15  ✓ 2 sources      Exports stream")
    assert _text(EVENTS[4]).startswith(" +01:15  ◐ 1 source       The PDF job")
    assert _text(EVENTS[5]) == " +01:38  ✗ contradicted   → review queue: Row cap: 200,000 or 100,000?"
    assert _text(EVENTS[7]) == " +01:58  ● commit e828d7e  consolidation [20:25]: report builder"
    assert "2 claims (1 ◐ 1 ✓) · 1 to review" in _text(EVENTS[8])


def test_ansi_no_color_has_no_escapes() -> None:
    assert "\x1b" not in to_ansi(layout(EVENTS[3]), color=False, width=200)
    assert "\x1b[38;5;114m" in to_ansi(layout(EVENTS[3]), color=True, width=200)


def test_truncates_to_width() -> None:
    line = to_ansi(layout(EVENTS[3]), color=False, width=30)
    assert len(line) == 30 and line.endswith("…")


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
    line = to_ansi(layout(hostile), color=False, width=200)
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
    assert abs(sum(slept) - (20.0 - HOLD_S)) < 1e-6
    lines = out.getvalue().splitlines()
    assert lines[0].startswith(" scout ▸") and lines[-1].startswith(" 2m22s")
