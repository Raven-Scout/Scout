from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from scout.lab import studies
from scout.lab.studies import first_sentence, iso_moment, plain, scan

RESEARCH = "knowledge-base/projects/p/research"


def put(root: Path, name: str, text: str) -> Path:
    path = root / RESEARCH / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "value, expected",
    [
        (date(2026, 12, 7), "2026-12-07"),
        (datetime(2026, 12, 7, 10, 46, 33), "2026-12-07T10:46"),
        ("2026-12-07T10:46:00+01:00", "2026-12-07T10:46"),
        ("started 2026-11-21 10:55", "2026-11-21T10:55"),
        ("TBD", None),
        (20261207, None),
        ("2026-13-45", None),
        (None, None),
    ],
)
def test_iso_moment(value, expected):
    assert iso_moment(value) == expected


def test_iso_moment_drops_offset_of_aware_datetime():
    from datetime import timedelta, timezone

    aware = datetime(2026, 12, 7, 10, 46, tzinfo=timezone(timedelta(hours=1)))
    assert iso_moment(aware) == "2026-12-07T10:46"


def test_verdict_line_headline(tmp_path):
    put(
        tmp_path,
        "a.md",
        "---\ntype: lab-experiment\nid: T1\nthread: t\nstatus: done\ncompleted: 2026-12-01\n---\n"
        "# Does a TTL help?\n\n**Pre-registered verdict: `KILL` (no gain at matched cost).** More.\n",
    )
    [note] = scan(tmp_path)
    assert note.headline == "Pre-registered verdict: KILL (no gain at matched cost)."
    assert note.verdict == "KILL" and note.title == "Does a TTL help?"
    assert (note.rel, note.thread, note.sid, note.status, note.date) == (
        f"{RESEARCH}/a.md",
        "t",
        "T1",
        "done",
        "2026-12-01",
    )


def test_plain_links():
    assert plain("[the paper](https://x) and [[a|Note A]] and [[b]]") == "the paper and Note A and b"


def test_plain_emphasis():
    assert plain("**b** *i* _u_ `c`") == "b i u c"


def test_long_headline_is_cut():
    cut = first_sentence("x" * 300)
    assert len(cut) == 200 and cut.endswith("…")


def test_first_sentence_stops_at_sentence_end():
    assert first_sentence("One. Two.") == "One."
    assert first_sentence("v1.5 is fine. Next") == "v1.5 is fine."


def test_frontmatter_headline_and_verdict_win(tmp_path):
    put(
        tmp_path,
        "a.md",
        "---\ntype: lab-experiment\nheadline: Short. Longer tail.\nverdict: mixed\n---\n# T\n\nBody line.\n",
    )
    [note] = scan(tmp_path)
    assert note.headline == "Short."
    assert note.verdict == "MIXED"


def test_headline_falls_back_to_first_body_line(tmp_path):
    put(tmp_path, "a.md", "---\ntype: lab-experiment\n---\n# T\n\n## Sub\n\nPlain *line* here. Rest.\n")
    [note] = scan(tmp_path)
    assert note.headline == "Plain line here." and note.verdict is None


def test_date_precedence(tmp_path):
    put(
        tmp_path,
        "a.md",
        "---\ntype: lab-experiment\ncompleted: 2026-12-03\ndate: 2026-12-02\nas_of: 2026-12-01\n---\n# A\n",
    )
    put(tmp_path, "b.md", "---\ntype: lab-experiment\ndate: 2026-12-02\nas_of: 2026-12-01\n---\n# B\n")
    put(tmp_path, "c.md", "---\ntype: lab-experiment\nas_of: 2026-12-01\n---\n# C\n")
    put(tmp_path, "d.md", "---\ntype: lab-experiment\n---\n# D\n")
    assert [n.date for n in scan(tmp_path)] == ["2026-12-03", "2026-12-02", "2026-12-01", None]


def test_prereg_since_and_study_since(tmp_path):
    put(tmp_path, "a.md", "---\ntype: lab-prereg\nregistered: 2026-12-06\nplanned: 2026-12-01\n---\n# A\n")
    put(tmp_path, "b.md", "---\ntype: lab-experiment\nregistered: 2026-12-06\nplanned: 2026-12-01\n---\n# B\n")
    assert [(n.type, n.since) for n in scan(tmp_path)] == [
        ("lab-prereg", "2026-12-06"),
        ("lab-experiment", "2026-12-01"),
    ]


def test_title_falls_back_to_frontmatter_then_stem(tmp_path):
    put(tmp_path, "a.md", "---\ntype: lab-experiment\ntitle: From FM\n---\nno heading\n")
    put(tmp_path, "b.md", "---\ntype: lab-experiment\n---\nno heading\n")
    assert [n.title for n in scan(tmp_path)] == ["From FM", "b"]


def test_other_types_are_ignored(tmp_path):
    put(tmp_path, "a.md", "---\ntype: lab-experiment-detail\n---\n# A\n")
    put(tmp_path, "b.md", "---\ntype: topic\n---\n# B\n")
    put(tmp_path, "c.md", "# No frontmatter\n")
    put(tmp_path, "d.md", "---\ntype: lab-experiment\n---\n# D\n")
    lab = tmp_path / "knowledge-base/lab/x"
    lab.mkdir(parents=True)
    (lab / "e.md").write_text("---\ntype: lab-experiment\n---\n# E\n", encoding="utf-8")
    assert [n.title for n in scan(tmp_path)] == ["D"]


def test_broken_notes_never_raise(tmp_path):
    put(tmp_path, "a.md", "---\ntype: lab-experiment\nbad: [unclosed\n---\n# A\n")
    put(tmp_path, "b.md", "---\ntype: lab-experiment\nthread: [a, b]\ncompleted: TBD\n---\n# B\n")
    put(tmp_path, "c.md", "---\n- just\n- a list\n---\n# C\n")
    put(tmp_path, "d.md", "---\ntype: lab-experiment\nunterminated\n")
    real = put(tmp_path, "real.md", "---\ntype: lab-experiment\n---\n# Real\n")
    (real.parent / "link.md").symlink_to(real)
    (real.parent / "bin.md").write_bytes(b"\xff\xfe\x00bad")
    notes = scan(tmp_path)
    assert [n.title for n in notes] == ["B", "Real"]
    assert notes[0].thread == "" and notes[0].date is None


def test_linked_project_and_research_folders_are_skipped(tmp_path):
    """``glob`` follows linked folders; a linked project or research folder could point outside the vault."""
    outside = tmp_path / "outside"
    (outside / "research").mkdir(parents=True)
    (outside / "research" / "x.md").write_text("---\ntype: lab-experiment\n---\n# Outside\n", encoding="utf-8")
    vault = tmp_path / "vault"
    put(vault, "in.md", "---\ntype: lab-experiment\n---\n# Inside\n")
    projects = vault / "knowledge-base/projects"
    (projects / "linked-project").symlink_to(outside)
    (projects / "q").mkdir()
    (projects / "q" / "research").symlink_to(outside / "research")
    assert [n.title for n in scan(vault)] == ["Inside"]


def test_other_notes_cost_their_frontmatter_only(tmp_path, monkeypatch):
    """Spec §1 scan cost: a note whose type is not a study's is never read past its frontmatter."""
    put(tmp_path, "topic.md", "---\ntype: topic\n---\n" + "body line\n" * 5000)
    put(tmp_path, "plain.md", "# No frontmatter\n" + "body line\n" * 5000)
    put(tmp_path, "open.md", "---\ntype: topic\n" + "key: value\n" * 5000)

    def no_body(handle):
        raise AssertionError("read the body of a note that is not a study")

    monkeypatch.setattr(studies, "_read_body", no_body)
    assert scan(tmp_path) == []


def test_no_projects_folder(tmp_path):
    assert scan(tmp_path) == []


def test_impossible_yaml_date_keeps_note_undated(tmp_path):
    put(
        tmp_path,
        "a.md",
        "---\ntype: lab-experiment\nid: T9\nstatus: done\ncompleted: 2026-13-45\n---\n# Late\n",
    )
    [note] = scan(tmp_path)
    assert note.sid == "T9" and note.title == "Late" and note.date is None
    assert note.bad_date == "completed: 2026-13-45"


def test_bad_date_is_none_when_a_later_key_is_valid(tmp_path):
    put(tmp_path, "a.md", "---\ntype: lab-experiment\ncompleted: TBD\ndate: 2026-11-21\n---\n# A\n")
    put(tmp_path, "b.md", "---\ntype: lab-experiment\n---\n# B\n")
    assert [(n.date, n.bad_date) for n in scan(tmp_path)] == [("2026-11-21", None), (None, None)]


@pytest.mark.parametrize(("raw", "sid"), [("7", "7"), ("T7", "T7"), ("true", ""), ("1.5", "")])
def test_frontmatter_id_may_be_a_bare_number(tmp_path, raw, sid):
    """YAML reads ``id: 7`` as an integer: it is still the study's id. A boolean or a float is not an id."""
    put(tmp_path, "a.md", f"---\ntype: lab-experiment\nid: {raw}\nthread: t\nstatus: done\n---\n# A\n")
    [note] = scan(tmp_path)
    assert note.sid == sid


def test_layout_v2_scans_every_spaces_projects_folder(tmp_path):
    """Layout v2 keeps projects in a space (knowledge-base/<space>/projects/), one folder per space."""
    (tmp_path / "scout" / "brain").mkdir(parents=True)  # what makes a vault layout v2 (scout.layout.layout_version)
    rel = "knowledge-base/work/projects/p/research/a.md"
    path = tmp_path / rel
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntype: lab-experiment\nid: T1\nthread: t\nstatus: done\ncompleted: 2026-12-01\n---\n# A study\n",
        encoding="utf-8",
    )
    assert [note.rel for note in scan(tmp_path)] == [rel]
