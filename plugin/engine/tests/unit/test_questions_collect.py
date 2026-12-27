"""scout.questions.collect: markers and digest rows from a vault, with space, passage, about and who asked."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import date
from pathlib import Path

import pytest

from scout.questions import collect, markers

TODAY = date(2026, 12, 14)
PROJECT = "knowledge-base/work/projects/client-renewals.md"
Q1 = "Who owns the renewal thread now: Priya or Sam?"


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    _write(v, "scout/brain/SKILL.md", "brain\n")
    _write(
        v,
        "scout-config.yaml",
        "spaces:\n  - key: work\n    default: true\n    visibility: normal\n"
        "  - key: personal\n    visibility: private\n",
    )
    return v


def _git(vault: Path, *args: str, when: str | None = None) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Alex",
        "GIT_AUTHOR_EMAIL": "alex@example.com",
        "GIT_COMMITTER_NAME": "Alex",
        "GIT_COMMITTER_EMAIL": "alex@example.com",
    }
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    subprocess.run(["git", "-C", str(vault), *args], check=True, capture_output=True, env=env)


def test_a_project_marker_has_space_heading_and_passage(vault: Path) -> None:
    _write(
        vault,
        PROJECT,
        "# Client renewals\n\n## People\n\nSlack says Priya took the thread over on 3 Dec. "
        f"[needs:ambiguous-record: {Q1}]\nThe issue is still assigned to Sam.\n\n## Later\n\nOther.\n",
    )
    (f,) = collect.collect(vault, today=TODAY)
    assert (f.source, f.kind, f.reason, f.question) == ("marker", "gap", "ambiguous-record", Q1)
    assert (f.file, f.line, f.space, f.heading) == (PROJECT, 5, "work", "People")
    assert f.passage == "Slack says Priya took the thread over on 3 Dec. The issue is still assigned to Sam."
    assert "needs:" not in f.passage
    assert f.id == markers.question_id(PROJECT, Q1)
    assert (f.about, f.due, f.asked_at, f.asked_by) == (None, None, None, None)


def test_a_bullet_is_its_own_passage(vault: Path) -> None:
    _write(
        vault,
        PROJECT,
        "## People\n\n- Priya owns billing.\n"
        "- Sam owns renewals [needs:head-only: Is Sam still on renewals after Q1?]\n"
        "- Alex reviews.\n",
    )
    (f,) = collect.collect(vault, today=TODAY)
    assert f.passage == "Sam owns renewals"


def test_a_table_cell_marker_gives_the_row_cells_joined(vault: Path) -> None:
    _write(
        vault,
        "knowledge-base/personal/projects/home.md",
        "# Home\n\n| Item | Owner | Note |\n|---|---|---|\n"
        "| Boiler | Sam | Service due [needs:go-ahead: Should Scout book the boiler service?] |\n",
    )
    (f,) = collect.collect(vault, today=TODAY)
    assert f.space == "personal"
    assert f.passage == "Boiler | Sam | Service due"


def test_a_context_note_gives_about_and_frontmatter_space(vault: Path) -> None:
    _write(
        vault,
        "action-items/context/TAXDUE.md",
        "---\nspace: personal\n---\n# Tax due\n\n"
        "Paid in March. [needs:private-channel: Did you already pay the older balance?]\n",
    )
    _write(vault, "action-items/context/PLAIN.md", "Note [needs:in-person: What was agreed on the call with Priya?]\n")
    found = {f.about: f for f in collect.collect(vault, today=TODAY)}
    assert found["TAXDUE"].space == "personal"
    assert found["PLAIN"].space is None


def test_about_comes_from_a_tag_in_the_passage(vault: Path) -> None:
    _write(
        vault,
        PROJECT,
        "Renewal is tracked as [#RENEW] this quarter. [needs:pick-one: Which plan should Priya offer?]\n\n"
        "No tag here. [needs:go-ahead: Should Scout chase Sam about it?]\n",
    )
    abouts = {f.reason: f.about for f in collect.collect(vault, today=TODAY)}
    assert abouts == {"pick-one": "RENEW", "go-ahead": None}


def test_daily_files_brain_and_archive_are_not_collected(vault: Path) -> None:
    marker = f"[needs:in-person: {Q1}]"
    _write(vault, "action-items/action-items-2026-12-14.md", f"- [ ] thing {marker}\n")
    _write(vault, "scout/brain/SKILL.md", f"Syntax: {marker}\n")
    _write(vault, "action-items/archive/old.md", f"{marker}\n")
    _write(vault, "scout/records/session-log.md", f"Run asked {marker}\n")
    found = collect.collect(vault, today=TODAY)
    assert [f.file for f in found] == ["scout/records/session-log.md"]


def test_two_equal_markers_in_one_file_are_one_question(vault: Path) -> None:
    marker = f"[needs:in-person: {Q1}]"
    _write(vault, PROJECT, f"One {marker}\n\nTwo {marker.lower()}\n")
    assert len(collect.collect(vault, today=TODAY)) == 1


def test_found_are_sorted_by_file_then_line(vault: Path) -> None:
    _write(vault, "knowledge-base/work/projects/b.md", "x [needs:in-person: Who said this in the call?]\n")
    _write(
        vault,
        "knowledge-base/work/projects/a.md",
        "x [needs:in-person: Who said this later on the call?]\n\n"
        "y [needs:in-person: Who said this first on the call?]\n",
    )
    got = [(f.file.rsplit("/", 1)[1], f.line) for f in collect.collect(vault, today=TODAY)]
    assert got == [("a.md", 1), ("a.md", 3), ("b.md", 1)]


def test_malformed_markers_are_listed_with_their_file(vault: Path) -> None:
    _write(vault, PROJECT, "a\n[needs:unsure: Who owns the renewal thread now?]\n")
    assert collect.collect(vault, today=TODAY) == []
    (bad,) = collect.malformed(vault)
    assert (bad.file, bad.line) == (PROJECT, 2) and bad.text.startswith("[needs:unsure")


def test_a_long_passage_is_cut_at_a_word(vault: Path) -> None:
    words = " ".join(["renewal"] * 200)
    _write(vault, PROJECT, f"{words} [needs:in-person: Who said this in the call?]\n")
    (f,) = collect.collect(vault, today=TODAY)
    assert f.passage.endswith("…") and len(f.passage) <= 601
    assert f.passage[:-1].endswith("renewal") and "renewa…" not in f.passage


def test_digest_rows_are_unsorted_questions_minus_those_with_a_marker(vault: Path) -> None:
    _write(vault, PROJECT, f"x [needs:ambiguous-record: {Q1}]\n")
    _write(
        vault,
        "action-items/action-items-2026-12-14.md",
        "# Action items\n\n### Your Input Needed\n\n| Item | What Scout needs | Priority |\n|---|---|---|\n"
        f"| [#RENEW] Renewals | {Q1} | High |\n"
        "| [#TAXDUE] Tax | Confirm the filing amount with Priya? | Medium |\n\n### Other\n\n"
        "| a | b | c |\n",
    )
    _write(
        vault,
        "action-items/action-items-2026-12-13.md",
        "### Your Input Needed\n\n| I | W | P |\n|--|--|--|\n| x | Old one? | H |\n",
    )
    found = collect.collect(vault, today=TODAY)
    digest = [f for f in found if f.source == "digest"]
    assert [f.question for f in digest] == ["Confirm the filing amount with Priya?"]
    (d,) = digest
    assert (d.kind, d.reason, d.about, d.space) == ("unsorted", "digest", "TAXDUE", None)
    assert d.id == markers.digest_id("Confirm the filing amount with Priya?")
    assert d.file == "action-items/action-items-2026-12-14.md"
    assert len([f for f in found if f.source == "marker"]) == 1


def test_a_v1_vault_has_no_spaces(tmp_path: Path) -> None:
    v = tmp_path / "v1"
    _write(v, "SKILL.md", "brain\n")
    _write(v, "knowledge-base/projects/p.md", "x [needs:in-person: Who said this in the call?]\n")
    (f,) = collect.collect(v, today=TODAY)
    assert f.space is None


def test_a_vault_without_git_has_no_asker(vault: Path) -> None:
    _write(vault, PROJECT, f"x [needs:in-person: {Q1}]\n")
    (f,) = collect.collect(vault, today=TODAY)
    assert (f.asked_at, f.asked_by) == (None, None)


def test_asked_at_and_by_come_from_the_commit_and_are_cached(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _git(vault, "init", "-q")
    _write(vault, PROJECT, "# Renewals\n\nIntro.\n")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "init", when="2026-12-01T09:00:00+01:00")
    _write(vault, PROJECT, f"# Renewals\n\nIntro [needs:ambiguous-record: {Q1}]\n")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "morning-consolidation [11:05]: updated renewals", when="2026-12-11T11:08:33+01:00")
    _write(
        vault,
        "knowledge-base/work/projects/other.md",
        "Other [needs:in-person: Who said this in the call?]\n",
    )
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "fix typo", when="2026-12-12T08:00:00+01:00")
    _write(
        vault,
        "knowledge-base/work/projects/new.md",
        "New [needs:head-only: What did Alex intend by this?]\n",
    )

    searches: list[tuple[str, str]] = []
    real = collect._git_log_search

    def counting(vault_: Path, file: str, text: str) -> list[tuple[str, str]]:
        searches.append((file, text))
        return real(vault_, file, text)

    monkeypatch.setattr(collect, "_git_log_search", counting)
    by_file = {f.file.rsplit("/", 1)[1]: f for f in collect.collect(vault, today=TODAY)}
    assert by_file["client-renewals.md"].asked_at == "2026-12-11T11:08:33+01:00"
    assert by_file["client-renewals.md"].asked_by == "morning-consolidation"
    assert by_file["other.md"].asked_at == "2026-12-12T08:00:00+01:00"
    assert by_file["other.md"].asked_by is None
    assert (by_file["new.md"].asked_at, by_file["new.md"].asked_by) == (None, None)
    cache = json.loads((vault / ".scout-cache" / "questions-asked.json").read_text())
    assert markers.question_id(PROJECT, Q1) in json.dumps(cache)

    searches.clear()
    again = {f.file.rsplit("/", 1)[1]: f for f in collect.collect(vault, today=TODAY)}
    assert again["client-renewals.md"].asked_by == "morning-consolidation"
    assert again["other.md"].asked_at == "2026-12-12T08:00:00+01:00"
    # Only the uncommitted marker is searched again; a committed one costs one search ever.
    assert [file for file, _ in searches] == ["knowledge-base/work/projects/new.md"]


def test_an_edited_file_does_not_search_a_cached_marker_again(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _git(vault, "init", "-q")
    _write(vault, PROJECT, f"x [needs:ambiguous-record: {Q1}]\n")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "dreaming [03:00]: seed", when="2026-12-11T03:00:00+01:00")
    assert collect.collect(vault, today=TODAY)[0].asked_by == "dreaming"
    _write(
        vault,
        PROJECT,
        f"y [needs:ambiguous-record: {Q1}]\nmore\n\nz [needs:head-only: What did Alex intend by this?]\n",
    )
    calls: list[str] = []
    real = collect._git_log_search
    monkeypatch.setattr(collect, "_git_log_search", lambda v, f, t: calls.append(t) or real(v, f, t))
    got = {f.reason: f for f in collect.collect(vault, today=TODAY)}
    assert got["ambiguous-record"].asked_by == "dreaming"
    assert calls == ["[needs:head-only: What did Alex intend by this?]"]


def test_a_marker_on_a_bullet_continuation_line_takes_the_whole_bullet(vault: Path) -> None:
    _write(
        vault,
        PROJECT,
        "## People\n\n- Priya owns billing.\n- Sam owns renewals since March\n"
        "  and Alex backs him up. [needs:head-only: Is Sam still on renewals after Q1?]\n- Next.\n",
    )
    (f,) = collect.collect(vault, today=TODAY)
    assert f.passage == "Sam owns renewals since March and Alex backs him up."


def test_markers_under_any_archive_folder_are_not_collected(vault: Path) -> None:
    _write(vault, "knowledge-base/work/projects/x/archive/old.md", f"x [needs:in-person: {Q1}]\n")
    _write(vault, "knowledge-base/work/projects/x/live.md", f"x [needs:in-person: {Q1}]\n")
    assert [f.file for f in collect.collect(vault, today=TODAY)] == ["knowledge-base/work/projects/x/live.md"]


def test_a_tag_in_the_question_wins_over_one_in_the_passage(vault: Path) -> None:
    _write(vault, PROJECT, "Tracked as [#TAXDUE] too. [needs:keep-or-drop: Is [#RENEW] still wanted?]\n")
    (f,) = collect.collect(vault, today=TODAY)
    assert f.question == "Is [#RENEW] still wanted?" and f.about == "RENEW"


# --- the digest table: cells split like Markdown, and the cap line is not a row (review I4) --------------------------

_DIGEST = "action-items/action-items-2026-12-14.md"
_TABLE = "# Action items\n\n### Your Input Needed\n\n| Item | What Scout needs | Priority |\n|---|---|---|\n"


def test_a_digest_row_keeps_an_aliased_wikilink_whole_and_matches_its_marker(vault: Path) -> None:
    aliased = "Did [[people/priya|Priya]] agree to the new renewal date?"
    _write(vault, PROJECT, f"x [needs:in-person: {aliased}]\n")
    for cell in (aliased, aliased.replace("|", "\\|")):
        _write(vault, _DIGEST, _TABLE + f"| [#RENEW] Renewals | {cell} | High |\n")
        found = collect.collect(vault, today=TODAY)
        assert [(f.source, f.question) for f in found] == [("marker", aliased)], cell


def test_an_escaped_pipe_in_a_digest_cell_is_a_pipe(vault: Path) -> None:
    _write(vault, _DIGEST, _TABLE + "| [#RENEW] Renewals | Is it Priya \\| Sam who signs the renewal? | High |\n")
    (d,) = collect.collect(vault, today=TODAY)
    assert d.question == "Is it Priya | Sam who signs the renewal?"
    assert d.passage == "[#RENEW] Renewals"


def test_the_more_line_written_as_a_row_is_not_a_question(vault: Path) -> None:
    _write(
        vault,
        _DIGEST,
        _TABLE + "| [#TAXDUE] Tax | Confirm the filing amount with Priya? | Medium |\n"
        "| | +3 more in Questions | |\n| | **+12 more** in Questions | |\n",
    )
    assert [f.question for f in collect.collect(vault, today=TODAY)] == ["Confirm the filing amount with Priya?"]


# --- a digest row for a question already settled is not a new one (review M5) --------------------------------------


def test_a_digest_row_for_a_settled_question_is_skipped(vault: Path) -> None:
    _write(
        vault,
        _DIGEST,
        _TABLE
        + f"| [#RENEW] Renewals | {Q1} | High |\n| [#TAXDUE] Tax | Confirm the filing amount with Priya? | M |\n",
    )
    found, _bad = collect.scan(vault, TODAY, settled=[Q1.upper()])
    assert [f.question for f in found] == ["Confirm the filing amount with Priya?"]


# --- one scan gives the questions and the malformed list (review M6) -----------------------------------------------


def test_scan_returns_questions_and_malformed_from_one_pass(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(vault, PROJECT, f"x [needs:ambiguous-record: {Q1}]\ny [needs:unsure: Which one is it, Alex?]\n")
    passes = []
    real = collect._files
    monkeypatch.setattr(collect, "_files", lambda *a: passes.append(1) or real(*a))
    found, bad = collect.scan(vault, TODAY)
    assert [f.question for f in found] == [Q1]
    assert [(b.file, b.line) for b in bad] == [(PROJECT, 2)]
    assert len(passes) == 1
