"""``scout.lab.feed``: a thread's dated results and "running now" list, built from the synthetic summary-drift
fixture plus hand-built study notes."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from scout.lab import feed, parser, paths
from scout.lab.model import Thread, TimelineEntry
from scout.lab.studies import PREREG_TYPE, STUDY_TYPE, StudyNote

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SLUG = "summary-drift"
E1_REL = "knowledge-base/lab/summary-drift/experiments/summary-drift-E1-baseline.md"


def study(
    sid: str,
    status: str = "done",
    *,
    date: str | None = None,
    since: str | None = None,
    typ: str = STUDY_TYPE,
    thread: str = SLUG,
    headline: str = "a headline",
    verdict: str | None = None,
) -> StudyNote:
    return StudyNote(
        rel=f"knowledge-base/projects/p/research/{sid}.md",
        type=typ,
        thread=thread,
        sid=sid,
        status=status,
        title=f"Title {sid}",
        date=date,
        since=since,
        headline=headline,
        verdict=verdict,
    )


T1 = study("T1", date="2026-11-21", verdict="PASS", headline="caching holds")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURES / "lab" / SLUG, paths.thread_dir(tmp_path, SLUG))
    return tmp_path


def load(vault: Path) -> tuple[Thread, list[TimelineEntry]]:
    thread = parser.load_thread(vault, SLUG)
    timeline = parser.parse_timeline(paths.timeline_path(vault, SLUG).read_text(encoding="utf-8"))
    return thread, timeline


def everything(_rel: str) -> bool:
    return True


def keys(f: feed.ThreadFeed) -> list[str]:
    return [i.key for i in f.items]


def test_feed_order_and_kinds(vault: Path) -> None:
    thread, timeline = load(vault)
    f = feed.build(vault, thread, timeline, [T1], visible=everything)
    assert keys(f) == ["run:2026-11-21T01:11", "study:T1", "experiment:E1", "question:Q1"]
    run, t1, e1, q1 = f.items
    assert (e1.date, e1.headline, e1.ref) == ("2026-11-20", "length rule missed 7 rewrites", E1_REL)
    assert e1.title == "Length rule on rewritten pages" and e1.verdict is None
    assert (t1.title, t1.headline, t1.verdict, t1.date, t1.ref) == (
        "Title T1",
        "caching holds",
        "PASS",
        "2026-11-21",
        T1.rel,
    )
    assert q1.date == "2026-11-20" and q1.ref is None and q1.title.startswith("Is changed length alone")
    assert q1.headline.startswith("no: it missed rewrites")
    assert run.ref is None and run.date == "2026-11-21T01:11"
    assert run.title == "went through the rewritten-pages export; drafted E2."
    assert run.headline.startswith("the length rule disagrees with a manual check")
    assert "question:Q2" not in keys(f)  # dropped
    assert f.private == 0 and f.in_progress == []


def test_item_json_has_the_eight_keys(vault: Path) -> None:
    thread, timeline = load(vault)
    f = feed.build(vault, thread, timeline, [T1], visible=everything)
    assert set(f.items[1].as_json()) == {"kind", "id", "title", "headline", "verdict", "date", "ref", "refs"}


def test_owner_entry_with_found_is_a_result(vault: Path) -> None:
    thread, _ = load(vault)
    timeline = [
        TimelineEntry("2026-11-22 09:30", "owner", ["**Did:** closed Q5.", "**Found:** the page types barely change."]),
        TimelineEntry("2026-11-20 13:05", "owner", ["Approved the thread."]),
    ]
    f = feed.build(vault, thread, timeline, [], visible=everything)
    [run] = [i for i in f.items if i.kind == "run"]
    assert run.id == "2026-11-22T09:30" and run.headline == "the page types barely change."
    assert not any(i.id == "2026-11-20T13:05" for i in f.items)


def test_experiment_tagged_timeline_entry_is_skipped(vault: Path) -> None:
    thread, _ = load(vault)
    timeline = [TimelineEntry("2026-11-22 09:30", "experiment", ["**Did:** ran E1.", "**Found:** it missed 7."])]
    f = feed.build(vault, thread, timeline, [], visible=everything)
    assert not any(i.kind == "run" for i in f.items)


def test_notes_for_other_threads_are_ignored(vault: Path) -> None:
    thread, timeline = load(vault)
    notes = [
        study("T7", date="2026-11-22", thread="other-thread"),
        study("T8", "running", since="2026-11-22", thread="other-thread"),
        study("T9", typ=PREREG_TYPE, status="registered", since="2026-11-22", thread="other-thread"),
    ]
    asked: list[str] = []
    f = feed.build(vault, thread, timeline, notes, visible=lambda rel: asked.append(rel) or True)
    assert keys(f) == ["run:2026-11-21T01:11", "experiment:E1", "question:Q1"]
    assert f.in_progress == [] and f.private == 0
    assert not any("T7" in r or "T8" in r or "T9" in r for r in asked)


def test_running_now(vault: Path) -> None:
    thread, timeline = load(vault)
    notes = [
        study("T2", "running", since="2026-11-21"),
        study("T3", typ=PREREG_TYPE, status="registered", since="2026-11-21"),
        study("T5", typ=PREREG_TYPE, status="registered", since="2026-11-10"),
        study("T5", "done", date="2026-11-20"),
        study("T6", typ=PREREG_TYPE, status="registered", since="2026-11-12"),
        study("T6", "running", since="2026-11-13"),
        study("T10", typ=PREREG_TYPE, status="registered", since=None),
    ]
    f = feed.build(vault, thread, timeline, notes, visible=everything)
    assert [(r.kind, r.id, r.since) for r in f.in_progress] == [
        ("study", "T2", "2026-11-21"),
        ("prereg", "T3", "2026-11-21"),
        ("study", "T6", "2026-11-13"),  # its prereg is covered by the running study (R4)
        ("prereg", "T10", None),  # undated last
    ]
    assert set(f.in_progress[0].as_json()) == {"kind", "id", "title", "since", "ref"}
    assert f.in_progress[0].ref == "knowledge-base/projects/p/research/T2.md"


def test_running_lab_experiment(vault: Path) -> None:
    note = paths.experiment_note(vault, SLUG, "E2")
    assert note is not None
    text = note.read_text(encoding="utf-8")
    note.write_text(text.replace("status: planned", "status: running\nstarted: 2026-11-22T08:15", 1), encoding="utf-8")
    front = paths.front_page(vault, SLUG)
    front.write_text(front.read_text(encoding="utf-8").replace("· planned ·", "· running ·"), encoding="utf-8")
    thread, timeline = load(vault)
    f = feed.build(vault, thread, timeline, [], visible=everything)
    [r] = f.in_progress
    assert (r.kind, r.id, r.since) == ("experiment", "E2", "2026-11-22T08:15")
    assert r.ref == "knowledge-base/lab/summary-drift/experiments/summary-drift-E2-section-hash.md"
    assert "experiment:E2" not in keys(f)


def test_planned_and_abandoned_studies_are_neither(vault: Path) -> None:
    thread, timeline = load(vault)
    notes = [
        study("T11", "planned", since="2026-11-21", date="2026-11-21"),
        study("T12", "abandoned", date="2026-11-21", since="2026-11-20"),
        study("T13", typ=PREREG_TYPE, status="abandoned", since="2026-11-20"),
    ]
    f = feed.build(vault, thread, timeline, notes, visible=everything)
    assert f.in_progress == [] and f.private == 0
    assert not any(k.startswith("study:") for k in keys(f))


def test_invisible_notes_are_counted_not_shown(vault: Path) -> None:
    thread, timeline = load(vault)
    t4 = study("T4", date="2026-11-22")
    t5 = study("T5", "running", since="2026-11-22")
    f = feed.build(vault, thread, timeline, [T1, t4, t5], visible=lambda rel: rel not in (t4.rel, t5.rel))
    assert "study:T4" not in keys(f) and "study:T1" in keys(f)
    assert f.in_progress == [] and f.private == 2


def test_invisible_experiment_note_is_counted_not_shown(vault: Path) -> None:
    thread, timeline = load(vault)
    f = feed.build(vault, thread, timeline, [], visible=lambda rel: rel != E1_REL)
    assert "experiment:E1" not in keys(f) and f.private == 1


def test_unreadable_unlabeled_experiment_note_is_absent_everywhere(vault: Path) -> None:
    (vault / E1_REL).write_bytes(b"\xff\xfe\x00 not utf-8")
    thread, timeline = load(vault)
    f = feed.build(vault, thread, timeline, [], visible=lambda rel: rel != E1_REL)
    assert not any(k.startswith("experiment:") for k in keys(f))
    assert all(r.kind != "experiment" for r in f.in_progress) and f.private == 1
    shown = feed.build(vault, thread, timeline, [], visible=everything)
    assert "experiment:E1" in keys(shown) and shown.private == 0


def test_a_private_done_study_does_not_hide_a_visible_prereg(vault: Path) -> None:
    thread, timeline = load(vault)
    prereg = study("T7", "registered", since="2026-11-21", typ=PREREG_TYPE)
    done = replace(study("T7", date="2026-11-22"), rel="knowledge-base/projects/p/research/T7-result.md")
    f = feed.build(vault, thread, timeline, [prereg, done], visible=lambda rel: rel != done.rel)
    assert [r.id for r in f.in_progress] == ["T7"] and f.private == 1
    full = feed.build(vault, thread, timeline, [prereg, done], visible=everything)
    assert full.in_progress == []  # a full reader sees the result, so the prereg is no longer running


def test_a_hidden_study_and_its_hidden_prereg_count_once(vault: Path) -> None:
    thread, timeline = load(vault)
    prereg = study("T7", "registered", since="2026-11-21", typ=PREREG_TYPE)
    done = replace(study("T7", date="2026-11-22"), rel="knowledge-base/projects/p/research/T7-result.md")
    f = feed.build(vault, thread, timeline, [prereg, done], visible=lambda rel: rel not in (prereg.rel, done.rel))
    assert f.in_progress == [] and "study:T7" not in keys(f) and f.private == 1
    lone = feed.build(vault, thread, timeline, [prereg], visible=lambda rel: rel != prereg.rel)
    assert lone.in_progress == [] and lone.private == 1  # a hidden prereg with no study still counts


def test_sort_is_newest_first_datetime_above_date_undated_last(vault: Path) -> None:
    thread, _ = load(vault)
    notes = [
        study("A", date="2026-12-01"),
        study("B", date="2026-12-01T09:00"),
        study("C", date=None),
        study("D", date="2026-12-02"),
        study("E", date="2026-12-01"),
    ]
    f = feed.build(vault, thread, [], notes, visible=everything)
    # A before E: stable; the fixture's E1 and Q1 (2026-11-20) come next; undated C is last
    assert keys(f) == ["study:D", "study:B", "study:A", "study:E", "experiment:E1", "question:Q1", "study:C"]


def test_items_are_not_capped(vault: Path) -> None:
    thread, _ = load(vault)
    notes = [study(f"S{i}", date="2026-12-01") for i in range(feed.FEED_LIMIT + 5)]
    f = feed.build(vault, thread, [], notes, visible=everything)
    assert feed.FEED_LIMIT == 50 and len(f.items) >= feed.FEED_LIMIT + 5


def test_results_since_same_day() -> None:
    def item(kind: str, id_: str, date: str | None) -> feed.FeedItem:
        return feed.FeedItem(kind, id_, "t", "h", None, date, None)

    items = [
        item("study", "T1", "2026-12-07"),
        item("study", "T2", "2026-12-07"),
        item("run", "2026-12-06T09:00", "2026-12-06T09:00"),
        item("study", "T9", None),
    ]
    assert feed.results_since(items, "2026-12-07T10:00", {"study:T1"}) == 1
    assert feed.results_since(items, "2026-12-05T10:00", set()) == 3
    assert feed.results_since(items, None, set()) == 3
    assert feed.results_since(items, "2026-12-08T00:00", set()) == 0


def test_results_since_compares_times_when_both_carry_one() -> None:
    def item(id_: str, date: str) -> feed.FeedItem:
        return feed.FeedItem("run", id_, "t", "h", None, date, None)

    items = [item("a", "2026-12-07T09:00"), item("b", "2026-12-07T10:00"), item("c", "2026-12-07T14:00")]
    assert feed.results_since(items, "2026-12-07T10:00", set()) == 1  # only c came after the stamp
    assert feed.results_since(items, "2026-12-07", set()) == 3  # an untimed stamp can't order same-day items
    assert feed.results_since([item("d", "2026-12-07")], "2026-12-07T10:00", set()) == 1


def test_standing(vault: Path) -> None:
    thread, timeline = load(vault)
    f = feed.build(vault, thread, timeline, [T1], visible=everything)
    thread.standing = None  # the fixture front page now carries a "Where it stands"; a page without one has none
    assert feed.standing(thread, f.items) is None

    thread.standing = "It holds on short tasks."
    thread.frontmatter["standing_as_of"] = "2026-11-20T10:00"
    thread.frontmatter["standing_covers"] = ["experiment:E1", "question:Q1"]
    got = feed.standing(thread, f.items)
    assert got == {"text": "It holds on short tasks.", "as_of": "2026-11-20T10:00", "results_since": 2}

    # What standing_set writes: a digest per item, which counts the same as the key #913 wrote.
    by_key = {i.key: i for i in f.items}
    digests = [feed.cover_digest(thread.slug, by_key[k]) for k in ("experiment:E1", "question:Q1")]
    thread.frontmatter["standing_covers"] = digests
    assert feed.standing(thread, f.items) == got
    thread.frontmatter["standing_covers"] = [feed.cover_digest("another-thread", by_key["experiment:E1"])]
    assert feed.standing(thread, f.items)["results_since"] == 4  # another thread's digest covers nothing here

    thread.frontmatter["standing_covers"] = "experiment:E1"  # not a list: ignored
    got = feed.standing(thread, f.items)
    assert got is not None and got["results_since"] == 4

    del thread.frontmatter["standing_as_of"]  # R6
    assert feed.standing(thread, f.items) == {"text": "It holds on short tasks.", "as_of": None, "results_since": 4}


@pytest.mark.parametrize("text", ["", "   ", "\n \n"])
def test_empty_standing_is_missing(vault: Path, text: str) -> None:
    """A '## Where it stands' heading with nothing under it says nothing: the same as no section."""
    thread, timeline = load(vault)
    f = feed.build(vault, thread, timeline, [T1], visible=everything)
    thread.standing = text
    assert feed.standing(thread, f.items) is None


def test_no_studies_at_all(vault: Path) -> None:
    thread, timeline = load(vault)
    f = feed.build(vault, thread, timeline, [], visible=everything)
    assert keys(f) == ["run:2026-11-21T01:11", "experiment:E1", "question:Q1"]
    assert f.in_progress == [] and f.private == 0
