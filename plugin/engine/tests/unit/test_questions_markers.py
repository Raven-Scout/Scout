"""scout.questions.markers: the ``[needs:<reason>: <question>]`` grammar, its kinds and its ids."""

from __future__ import annotations

from datetime import date

import pytest

from scout.questions import markers

REASONS = {
    "in-person": "gap",
    "head-only": "gap",
    "private-channel": "gap",
    "pre-scout": "gap",
    "ambiguous-record": "gap",
    "go-ahead": "decision",
    "pick-one": "decision",
    "keep-or-drop": "decision",
    "standing-rule": "decision",
}


def test_kinds_are_the_closed_table() -> None:
    assert [k.key for k in markers.KINDS] == ["gap", "decision", "unsorted"]
    by_kind = {k.key: [r.key for r in k.reasons] for k in markers.KINDS}
    assert by_kind["gap"] == ["in-person", "head-only", "private-channel", "pre-scout", "ambiguous-record"]
    assert by_kind["decision"] == ["go-ahead", "pick-one", "keep-or-drop", "standing-rule"]
    assert by_kind["unsorted"] == ["digest"]
    labels = {r.key: r.label for k in markers.KINDS for r in k.reasons}
    assert labels["in-person"] == "Said in person"
    assert labels["go-ahead"] == "Needs your go-ahead"
    assert labels["digest"] == "From the digest"
    assert {k.key: k.label for k in markers.KINDS}["gap"] == "Knowledge gap"


@pytest.mark.parametrize(("reason", "kind"), sorted(REASONS.items()))
def test_each_reason_parses_and_maps_to_its_kind(reason: str, kind: str) -> None:
    found, bad = markers.find(f"Renewal is open [needs:{reason}: Who owns the renewal thread now?]")
    assert bad == []
    assert [(m.reason, m.question) for m in found] == [(reason, "Who owns the renewal thread now?")]
    assert markers.kind_of(reason) == kind


def test_kind_of_digest_and_unknown() -> None:
    assert markers.kind_of("digest") == "unsorted"
    with pytest.raises(KeyError):
        markers.kind_of("nope")


def test_a_wikilink_inside_the_question_parses_whole() -> None:
    found, bad = markers.find("x [needs:pick-one: Should [[Priya]] or [[Sam]] take the renewal?] y")
    assert bad == []
    assert found[0].question == "Should [[Priya]] or [[Sam]] take the renewal?"


@pytest.mark.parametrize(
    "text",
    [
        "[needs:in-person: Why?]",  # 4 characters
        "[needs:in-person: Sevens?]",  # 7 characters
        "[needs:in-person: Who owns the renewal thread now]",  # no ?
        "[needs:unsure: Who owns the renewal thread now?]",  # unknown reason
        "[needs:in-person: Priya or Sam | who owns it?]",  # a pipe
        "[needs:in-person: Who owns the [x] renewal thread?]",  # a nested [x]
        "[needs:in-person: Is [#] still the tag we want here?]",  # an empty tag
        "[needs:in-person: Is [#TOOLONGTAGNAME123] still wanted?]",  # a tag over 12 characters
        "[needs:in-person: Who owns the renewal thread now?",  # never closed
        "[needs:in-person: " + "a" * 300 + "?]",  # 301 characters
    ],
)
def test_malformed_markers_are_reported_not_dropped(text: str) -> None:
    found, bad = markers.find("intro\n" + text + "\n")
    assert found == []
    assert len(bad) == 1 and bad[0].line == 2 and bad[0].text.startswith("[needs:")


def test_boundary_lengths_parse() -> None:
    eight = "Why now?"  # 8
    assert len(eight) == 8
    assert len(markers.find(f"[needs:in-person: {eight}]")[0]) == 1
    long_q = "a" * 299 + "?"
    assert len(markers.find(f"[needs:in-person: {long_q}]")[0]) == 1


def test_markers_in_code_are_not_questions() -> None:
    text = (
        "```\n[needs:in-person: Who owns the renewal thread now?]\n```\n"
        "Syntax is `[needs:in-person: Who owns the renewal thread now?]` here.\n"
        "~~~md\n[needs:bogus: nope]\n~~~\n"
    )
    assert markers.find(text) == ([], [])


def test_two_markers_on_a_line_give_two() -> None:
    line = "A [needs:in-person: Who said it in the call?] and B [needs:go-ahead: Should Scout draft the reply?]"
    found, bad = markers.find(line)
    assert bad == []
    assert [m.reason for m in found] == ["in-person", "go-ahead"]
    assert all(m.line == 1 for m in found)
    assert line[found[0].start : found[0].end] == "[needs:in-person: Who said it in the call?]"


def test_line_numbers_and_offsets() -> None:
    text = "one\ntwo [needs:head-only: What did Alex intend by this?]\nthree"
    (m,), _ = markers.find(text)
    assert m.line == 2
    assert text[m.start : m.end] == "[needs:head-only: What did Alex intend by this?]"


def test_by_date_parses_and_an_impossible_date_is_malformed() -> None:
    (m,), bad = markers.find("[needs:go-ahead by 2026-12-19: Should Scout pay PROJ-1234 invoice?]")
    assert bad == [] and m.due == date(2026, 12, 19) and m.reason == "go-ahead"
    found, bad = markers.find("[needs:go-ahead by 2026-02-30: Should Scout pay PROJ-1234 invoice?]")
    assert found == [] and len(bad) == 1
    (m,), _ = markers.find("[needs:go-ahead: Should Scout pay PROJ-1234 invoice?]")
    assert m.due is None


def test_question_id_is_stable_across_case_punctuation_and_spacing() -> None:
    a = markers.question_id("knowledge-base/work/p.md", "Who owns the renewal thread now: Priya or Sam?")
    b = markers.question_id("knowledge-base/work/p.md", "  who OWNS the renewal  thread now - Priya, or Sam ")
    assert a == b and a.startswith("q-") and len(a) == 14
    assert a != markers.question_id("knowledge-base/work/other.md", "Who owns the renewal thread now: Priya or Sam?")
    assert a != markers.question_id("knowledge-base/work/p.md", "Who owns the renewal thread now: Priya or Alex?")


def test_digest_id_is_stable_and_apart_from_marker_ids() -> None:
    d = markers.digest_id("Confirm the [#TAXDUE] amount?")
    assert d == markers.digest_id("confirm the  #TAXDUE amount")
    assert d.startswith("q-") and len(d) == 14
    assert d != markers.question_id("", "Confirm the [#TAXDUE] amount?")


def test_an_action_item_tag_inside_the_question_parses_whole() -> None:
    found, bad = markers.find("x [needs:keep-or-drop: Is [#RENEW] still wanted?]")
    assert bad == []
    assert found[0].question == "Is [#RENEW] still wanted?"


def test_a_newline_after_the_colon_is_not_a_question() -> None:
    found, bad = markers.find("[needs:in-person:\nWho owns it?]")
    assert found == [] and len(bad) == 1


def test_a_malformed_span_ends_at_the_next_marker_on_the_line() -> None:
    line = "[needs:bogus: nope [needs:go-ahead: Should Scout draft the reply?]"
    found, bad = markers.find(line)
    assert [m.reason for m in found] == ["go-ahead"]
    assert [b.text for b in bad] == ["[needs:bogus: nope "]
