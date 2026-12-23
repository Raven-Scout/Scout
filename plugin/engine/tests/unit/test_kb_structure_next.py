"""Tests for `scoutctl kb structure --next`: what the nightly KB pass can't pick, and what it resumes."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli
from scout.config import today
from scout.kb import structure
from scout.kb.privacy import load_policy
from scout.kb.structure import (
    RESUME_DAYS,
    cmd_structure,
    load_structure_config,
    missing_sections,
    next_target,
    structure_rows,
)

runner = CliRunner()


@pytest.fixture(autouse=True)
def _no_nightly_size_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests use 16-20 KB pages to exercise the pick's order and resume. Pages over
    ``nightly_max_bytes`` leave the pick (test_kb_structure_linked_and_pick.py), so lift it here."""
    monkeypatch.setattr(structure, "NIGHTLY_MAX_BYTES", 10**9)


def archive_copy(name: str, vault: Path, days_ago: int) -> str:
    return f"{name}-{today(vault) - dt.timedelta(days=days_ago)}-pre-restructure.md"


SECTIONS = ["Where it stands", "What's next", "Key decisions", "Open questions", "People", "Go deeper", "History"]
P = "knowledge-base/projects"
PRIVATE_NOTE = "---\nvisibility: private\n---\nnot movable\n"


def page(
    name: str, *, priority: str = "🟢", as_of: str | None = "2026-10-01", frontmatter: str = "", extra: str = ""
) -> str:
    fm = f'name: {name}\ntype: project\npriority: "{priority} P2"\n'
    fm += f"as_of: {as_of}\n" if as_of else ""
    body = "".join(f"## {s}\nNone right now.\n\n" for s in SECTIONS)
    return f"---\n{fm}{frontmatter}---\n# {name.title()}\n\n{body}{extra}"


def rows_by_name(root: Path) -> dict[str, dict]:
    return {r["project"]: r for r in structure_rows(root)}


def picked(root: Path) -> str | None:
    target = next_target(structure_rows(root))
    return target["project"] if target else None


def test_next_skips_pages_the_pass_must_not_copy(kb_repo) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{P}/gadgets/gadgets.md']\n")
    kb_repo.write(
        f"{P}/widgets/widgets.md", page("widgets", priority="🔴", as_of=None, frontmatter="visibility: private\n")
    )
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", priority="🔴", as_of=None))
    kb_repo.write(f"{P}/sprockets/sprockets.md", page("sprockets", as_of=None))
    rows = rows_by_name(kb_repo.root)
    assert not rows["widgets"]["rebuild_target"] and not rows["widgets"]["conforms"]
    assert not rows["gadgets"]["rebuild_target"] and rows["sprockets"]["rebuild_target"]
    result = runner.invoke(cli.app, ["kb", "structure", "--next", "--repo", str(kb_repo.root)])
    assert result.output.splitlines()[0] == "sprockets"
    table = runner.invoke(cli.app, ["kb", "structure", "--repo", str(kb_repo.root)]).output
    assert sum("[--next skips]" in line for line in table.splitlines()) == 2


def test_next_skips_a_local_only_page(kb_repo) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  local_only_add: ['{P}/widgets/**']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🔴", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    assert picked(kb_repo.root) == "gadgets"


def test_next_is_empty_when_only_unfixable_pages_are_left(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None, frontmatter="visibility: private\n"))
    result = runner.invoke(cli.app, ["kb", "structure", "--next", "--repo", str(kb_repo.root)])
    assert result.output == "\n"


def test_a_loose_private_file_alone_does_not_pin_the_target(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🔴"))
    kb_repo.write(f"{P}/widgets/secret.md", PRIVATE_NOTE)
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    rows = rows_by_name(kb_repo.root)
    assert not rows["widgets"]["conforms"] and not rows["widgets"]["rebuild_target"]
    assert picked(kb_repo.root) == "gadgets"


def test_a_loose_private_file_with_other_work_left_stays_a_target(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets"))
    kb_repo.write(f"{P}/widgets/secret.md", PRIVATE_NOTE)
    kb_repo.write(f"{P}/widgets/notes.md", "movable\n")
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    kb_repo.write(f"{P}/gadgets/secret.md", PRIVATE_NOTE)
    rows = rows_by_name(kb_repo.root)
    assert rows["widgets"]["rebuild_target"] and rows["gadgets"]["rebuild_target"]


def old_shape_page(name: str, **kwargs) -> str:
    """A big page that hasn't been rewritten yet: no standard sections."""
    return page(name, **kwargs).replace("## ", "### ") + "x" * 17000


def test_next_resumes_a_half_rebuilt_page_first(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🔴", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", old_shape_page("gadgets"))
    kb_repo.write(f"{P}/gadgets/archive/{archive_copy('gadgets', kb_repo.root, 3)}", "the old page\n")
    assert rows_by_name(kb_repo.root)["gadgets"]["resume"]
    assert picked(kb_repo.root) == "gadgets"


def test_an_old_archive_copy_does_not_jump_the_queue(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🔴", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", old_shape_page("gadgets"))
    kb_repo.write(f"{P}/gadgets/archive/{archive_copy('gadgets', kb_repo.root, RESUME_DAYS + 1)}", "the old page\n")
    assert not rows_by_name(kb_repo.root)["gadgets"]["resume"]
    assert picked(kb_repo.root) == "widgets"


def test_a_rewritten_page_still_over_budget_does_not_resume(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🟢", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", priority="🔴", extra="x" * 17000))
    kb_repo.write(f"{P}/gadgets/archive/{archive_copy('gadgets', kb_repo.root, 3)}", "the old page\n")
    row = rows_by_name(kb_repo.root)["gadgets"]
    assert row["rebuild_target"] and not row["resume"]
    assert picked(kb_repo.root) == "widgets"


# ----- pages that only need shrinking ---------------------------------------------------


def test_a_page_failing_only_on_size_waits_behind_a_lower_priority_page(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🟢", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", priority="🔴", extra="x" * 17000))
    assert picked(kb_repo.root) == "widgets"


def test_a_page_failing_only_on_narration_waits_behind_a_lower_priority_page(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🟢", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", priority="🔴", extra="Last verified today.\n"))
    assert picked(kb_repo.root) == "widgets"


def test_a_big_page_is_still_picked_once_nothing_else_is_left(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets"))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", extra="x" * 17000))
    assert picked(kb_repo.root) == "gadgets"


def test_pages_that_only_need_shrinking_go_by_priority_then_size(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🟢", extra="x" * 20000))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", priority="🔴", extra="x" * 16000))
    kb_repo.write(f"{P}/gizmos/gizmos.md", page("gizmos", priority="🔴", extra="x" * 18000))
    assert [r["project"] for r in structure_rows(kb_repo.root)] == ["gizmos", "gadgets", "widgets"]


@pytest.mark.parametrize(
    "stray",
    [
        pytest.param({"odd/note.md": "a note\n"}, id="an odd subfolder"),
        pytest.param({"notes.md": PRIVATE_NOTE}, id="a pinned loose file"),
    ],
)
def test_what_no_night_can_clear_does_not_lift_a_big_page(kb_repo, stray: dict[str, str]) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🟢", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", priority="🔴", extra="x" * 17000))
    for name, text in stray.items():
        kb_repo.write(f"{P}/gadgets/{name}", text)
    assert rows_by_name(kb_repo.root)["gadgets"]["rebuild_target"]
    assert picked(kb_repo.root) == "widgets"


@pytest.mark.parametrize(
    ("big", "extra_file"),
    [
        pytest.param({"as_of": None}, None, id="no as_of"),
        pytest.param({}, "notes.md", id="a loose file a night can move"),
    ],
)
def test_a_big_page_with_other_work_left_keeps_its_place(kb_repo, big: dict, extra_file: str | None) -> None:
    # The smaller page fails on a loose file at the same `as_of`, so only priority × staleness
    # tells them apart: a missing `as_of` counts as the most behind a page can be (pick_score).
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🟢"))
    kb_repo.write(f"{P}/widgets/notes.md", "a note\n")
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", priority="🔴", extra="x" * 17000, **big))
    if extra_file:
        kb_repo.write(f"{P}/gadgets/{extra_file}", "a note\n")
    assert picked(kb_repo.root) == "gadgets"


# ----- a share where the rebuild writes ------------------------------------------------


def test_next_skips_a_folder_with_a_shared_subfolder(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🔴", as_of=None))
    kb_repo.write(f"{P}/widgets/knowledge/widgets-notes.md", "n\n")
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    args = ["kb", "share", f"{P}/widgets/knowledge", "--with", "alex@example.com", "--yes", "--repo", str(kb_repo.root)]
    assert runner.invoke(cli.app, args).exit_code == 0
    assert not rows_by_name(kb_repo.root)["widgets"]["rebuild_target"]
    assert picked(kb_repo.root) == "gadgets"


def test_next_skips_a_share_on_a_subfolder_with_nothing_in_it_yet(kb_repo) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{P}/widgets/archive/**']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert not rows_by_name(kb_repo.root)["widgets"]["rebuild_target"]
    assert picked(kb_repo.root) is None


def test_next_skips_a_folder_holding_one_shared_note(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(f"{P}/widgets/knowledge/widgets-notes.md", "---\nfederation_scope: org\n---\nn\n")
    row = rows_by_name(kb_repo.root)["widgets"]
    assert not row["rebuild_target"] and not row["resume"] and not row["conforms"]
    table = runner.invoke(cli.app, ["kb", "structure", "--repo", str(kb_repo.root)]).output
    assert "[--next skips]" in table


def test_next_skips_a_shared_note_in_a_sub_project(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(f"{P}/widgets/widgets-api/widgets-api.md", "---\nfederation_scope: org\n---\nn\n")
    assert picked(kb_repo.root) is None


def test_next_skips_a_path_share_that_only_an_existing_note_matches(kb_repo) -> None:
    """A folder the probes don't look in: only classifying the note itself finds this share."""
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{P}/widgets/widgets-api/**']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(f"{P}/widgets/widgets-api/widgets-api.md", "no frontmatter\n")
    assert picked(kb_repo.root) is None


def test_a_note_with_a_quoted_frontmatter_key_is_still_found(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(f"{P}/widgets/knowledge/widgets-notes.md", '---\n"federation_scope": org\n---\nn\n')
    assert picked(kb_repo.root) is None


def test_a_note_with_an_escaped_frontmatter_key_is_still_found(kb_repo) -> None:
    """The escape is the one way text can hide the key from a substring check."""
    note = '---\n"federation\\x5fscope": org\n---\nn\n'
    assert "federation_scope" not in note
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(f"{P}/widgets/knowledge/widgets-notes.md", note)
    assert picked(kb_repo.root) is None


def test_a_harmless_backslash_in_frontmatter_is_classified_and_not_a_share(kb_repo, monkeypatch) -> None:
    from scout.kb import structure

    rel = f"{P}/widgets/knowledge/widgets-notes.md"
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(rel, '---\nname: "a \\"quoted\\" name"\n---\nn\n')
    seen: list[str] = []
    real = structure.classify

    def spy(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(structure, "classify", spy)
    assert picked(kb_repo.root) == "widgets"
    assert rel in seen


def test_a_backslash_in_the_body_is_not_classified(kb_repo, monkeypatch) -> None:
    from scout.kb import structure

    rel = f"{P}/widgets/knowledge/widgets-notes.md"
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(rel, "---\nname: plain\n---\nA path like C:\\temp in the body.\n")
    seen: list[str] = []
    real = structure.classify

    def spy(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(structure, "classify", spy)
    assert picked(kb_repo.root) == "widgets"
    assert rel not in seen


def test_plain_notes_are_not_classified_when_nothing_could_share_them(kb_repo, monkeypatch) -> None:
    from scout.kb import structure

    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(f"{P}/widgets/knowledge/widgets-notes.md", "---\nname: a plain note\n---\nn\n")
    seen: list[str] = []
    real = structure.classify

    def spy(rel, *args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(rel)
        return real(rel, *args, **kwargs)

    monkeypatch.setattr(structure, "classify", spy)
    assert picked(kb_repo.root) == "widgets"
    assert f"{P}/widgets/knowledge/widgets-notes.md" not in seen


def test_a_share_elsewhere_does_not_skip_the_folder(kb_repo) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{P}/gadgets/knowledge/**']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) == "widgets"


@pytest.mark.parametrize(
    "glob",
    [
        "knowledge-base/projects/*/knowledge/*-decisions.md",  # the note step 5.2 names
        "knowledge-base/projects/*/knowledge/topic-*.md",
        "knowledge-base/projects/widgets/knowledge/widgets-decisions.md",
        "knowledge-base/projects/*/archive/*-pre-restructure.md",
    ],
)
def test_next_skips_a_share_on_any_note_name_a_rebuild_could_write(kb_repo, glob: str) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{glob}']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) is None


def test_next_skips_a_federation_default_on_one_note(kb_repo) -> None:
    kb_repo.write(
        "scout-config.yaml",
        "privacy:\n  federation: {enabled: true}\n  federation_defaults:\n"
        f"    - {{glob: '{P}/widgets/knowledge/widgets-decisions.md', scope: ['person:alex@example.com']}}\n",
    )
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) is None


def test_a_default_that_shares_nothing_does_not_shadow_a_real_share(kb_repo) -> None:
    kb_repo.write(
        "scout-config.yaml",
        "privacy:\n  federation: {enabled: true}\n  federation_defaults:\n"
        f"    - {{glob: '{P}/widgets/knowledge/private-*.md', scope: none}}\n"
        f"    - {{glob: '{P}/widgets/knowledge/**', scope: ['person:alex@example.com']}}\n",
    )
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) is None


def test_next_skips_every_page_when_source_notes_are_shared(kb_repo) -> None:
    kb_repo.write("scout-config.yaml", "privacy:\n  shared_files_add: ['knowledge-base/sources/**']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    rows = rows_by_name(kb_repo.root)
    assert not rows["widgets"]["rebuild_target"] and not rows["gadgets"]["rebuild_target"]
    table = runner.invoke(cli.app, ["kb", "structure", "--repo", str(kb_repo.root)]).output
    assert sum("[--next skips]" in line for line in table.splitlines()) == 2


def test_next_skips_a_federation_default_on_meeting_source_notes(kb_repo) -> None:
    kb_repo.write(
        "scout-config.yaml",
        "privacy:\n  federation: {enabled: true}\n  federation_defaults:\n"
        "    - {glob: 'knowledge-base/sources/**', scope: ['person:alex@example.com']}\n",
    )
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) is None


def test_a_federation_default_with_sharing_off_does_not_skip(kb_repo) -> None:
    kb_repo.write(
        "scout-config.yaml",
        "privacy:\n  federation: {enabled: false}\n  federation_defaults:\n"
        "    - {glob: 'knowledge-base/sources/**', scope: ['person:alex@example.com']}\n",
    )
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) == "widgets"


def federated(*defaults: str) -> str:
    rows = "".join(f"    - {{glob: '{g}', scope: ['person:alex@example.com']}}\n" for g in defaults)
    return f"privacy:\n  federation: {{enabled: true}}\n  federation_defaults:\n{rows}"


def test_a_real_share_of_one_new_source_note_does_not_stop_the_pass(kb_repo, monkeypatch) -> None:
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    day = today(kb_repo.root)
    note = f"knowledge-base/sources/{day:%Y-%m}/{day}-kickoff.md"
    kb_repo.write("scout-config.yaml", "privacy:\n  federation: {enabled: true}\n")
    kb_repo.write(note, "---\nkind: meeting\n---\nn\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    share = ["kb", "share", note, "--with", "alex@example.com", "--yes", "--repo", str(kb_repo.root)]
    assert runner.invoke(cli.app, share).exit_code == 0
    assert note in (kb_repo.root / "scout-config.yaml").read_text()
    assert picked(kb_repo.root) == "widgets"


@pytest.mark.parametrize(
    "glob",
    [
        "**/shared-notes.md",
        "knowledge-base/**/roster.md",
        f"{P}/*/knowledge/shared.md",
        "knowledge-base/sources/2026-09/2026-09-14-kickoff.md",
    ],
)
@pytest.mark.parametrize("federation", [False, True], ids=["glob", "default"])
def test_an_exact_file_name_a_rebuild_wont_write_does_not_stop_the_pass(kb_repo, glob: str, federation: bool) -> None:
    config = federated(glob) if federation else f"privacy:\n  shared_files_add: ['{glob}']\n"
    kb_repo.write("scout-config.yaml", config)
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) == "widgets"


@pytest.mark.parametrize(
    "glob",
    [
        "knowledge-base/sources/2026-09/**",
        "knowledge-base/sources/2025-*/**",
        "knowledge-base/sources/*/2026-09-14-*.md",
        "knowledge-base/sources/2026-09/*-kickoff.md",
        "knowledge-base/**/2026-09-14-*.md",
    ],
)
@pytest.mark.parametrize("federation", [False, True], ids=["glob", "default"])
def test_a_wildcard_share_on_an_older_month_of_sources_skips(kb_repo, glob: str, federation: bool) -> None:
    config = federated(glob) if federation else f"privacy:\n  shared_files_add: ['{glob}']\n"
    kb_repo.write("scout-config.yaml", config)
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) is None


def _defaults(*entries: tuple[str, str]) -> str:
    rows = "".join(f"    - {{glob: '{glob}', scope: {scope}}}\n" for glob, scope in entries)
    return f"privacy:\n  federation: {{enabled: true}}\n  federation_defaults:\n{rows}"


ALEX = "['person:alex@example.com']"
TEAM = "['group:team']"


@pytest.mark.parametrize("scope", ["org", TEAM], ids=["org", "group"])
def test_a_wildcard_default_does_not_hide_a_person_default_on_sources(kb_repo, scope: str) -> None:
    """A meeting note's ceiling leaves nothing of the first scope, but the person default is the real match."""
    glob = "knowledge-base/sources/*/*-shared.md"
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write("scout-config.yaml", _defaults((glob, scope)))
    assert picked(kb_repo.root) == "widgets"
    kb_repo.write("scout-config.yaml", _defaults((glob, scope), ("knowledge-base/sources/2026-09/**", ALEX)))
    assert picked(kb_repo.root) is None


@pytest.mark.parametrize("scope", ["org", TEAM], ids=["org", "group"])
def test_a_wildcard_default_across_folders_does_not_hide_a_person_default_on_sources(kb_repo, scope: str) -> None:
    """The sources check on its own: this glob reaches the project folder too, which stops the pass by itself."""
    first = ("knowledge-base/**/x-*.md", scope)
    kb_repo.write("scout-config.yaml", _defaults(first))
    assert not structure._new_sources_shared(load_policy(kb_repo.root), DAY)
    kb_repo.write("scout-config.yaml", _defaults(first, ("knowledge-base/sources/2026-09/**", ALEX)))
    assert structure._new_sources_shared(load_policy(kb_repo.root), DAY)


@pytest.mark.parametrize("first", ["knowledge-base/sources/**", "knowledge-base/**", "**"])
def test_a_default_on_every_source_note_does_shadow_the_one_behind_it(kb_repo, first: str) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write("scout-config.yaml", _defaults((first, TEAM), ("knowledge-base/sources/2026-09/**", ALEX)))
    day = today(kb_repo.root)
    assert not structure._new_sources_shared(load_policy(kb_repo.root), day)


DAY = dt.date(2026, 12, 22)
SOURCES = "knowledge-base/sources"


@pytest.mark.parametrize(
    "first",
    [
        f"{SOURCES}/2026-12/**",
        f"{SOURCES}/2026-12/*",
        f"{SOURCES}/2026-1?/**",
        f"{SOURCES}/2026-12/2026-12-22-new-note.md",
        f"{SOURCES}/*/2026-12-22-new-note.md",
    ],
)
def test_a_default_on_one_month_or_name_does_not_hide_one_on_another_month(kb_repo, first: str) -> None:
    """A rebuild files a source note under its own date, so the current month's default says nothing of the rest."""
    older = (f"{SOURCES}/2026-11/**", ALEX)
    for entries in ([(first, TEAM), older], [older, (first, TEAM)], [older]):
        kb_repo.write("scout-config.yaml", _defaults(*entries))
        assert structure._new_sources_shared(load_policy(kb_repo.root), DAY), entries
    kb_repo.write("scout-config.yaml", _defaults((first, TEAM)))  # a source note's ceiling leaves no group
    assert not structure._new_sources_shared(load_policy(kb_repo.root), DAY)


@pytest.mark.parametrize("first", [f"{SOURCES}/**", f"{SOURCES}/*/*", "knowledge-base/*/*/*", "*/**"])
def test_a_default_on_every_month_hides_the_ones_behind_it_and_not_before_it(kb_repo, first: str) -> None:
    every, older = (first, TEAM), (f"{SOURCES}/2026-11/**", ALEX)
    kb_repo.write("scout-config.yaml", _defaults(every, older))
    assert not structure._new_sources_shared(load_policy(kb_repo.root), DAY)
    kb_repo.write("scout-config.yaml", _defaults(older, every))
    assert structure._new_sources_shared(load_policy(kb_repo.root), DAY)


def test_a_default_on_one_name_does_not_hide_the_one_on_its_project_folder(kb_repo) -> None:
    folder = f"{P}/widgets/knowledge"
    note = f"{folder}/widgets-new-note.md"
    kb_repo.write("scout-config.yaml", _defaults((note, TEAM), (f"{folder}/**", ALEX)))
    policy = load_policy(kb_repo.root)
    assert structure._probe_wider(policy, note, None, ("group:team",), every=(folder, 1))
    assert not structure._probe_wider(policy, note, None, ("group:team",))  # that one note only


def test_a_wildcard_default_does_not_hide_a_wider_one_in_the_project_folder(kb_repo) -> None:
    folder = f"{P}/widgets/knowledge"
    note = f"{folder}/widgets-new-note.md"
    kb_repo.write("scout-config.yaml", _defaults((f"{folder}/x-*.md", TEAM), (f"{folder}/**", ALEX)))
    policy = load_policy(kb_repo.root)
    assert structure._probe_wider(policy, note, None, ("group:team",), every=(folder, 1))
    for first in (f"{folder}/**", f"{folder}/*", f"{P}/*/knowledge/*", f"{P}/**"):
        kb_repo.write("scout-config.yaml", _defaults((first, TEAM), (f"{folder}/**", ALEX)))
        policy = load_policy(kb_repo.root)
        assert not structure._probe_wider(policy, note, None, ("group:team",), every=(folder, 1)), first


@pytest.mark.parametrize(
    "glob",
    ["*.md", "*-shared.md", "knowledge-base/*.md", "knowledge-base/*/draft-*.md", "knowledge-base/people/*/*.md"],
)
@pytest.mark.parametrize("federation", [False, True], ids=["glob", "default"])
def test_a_wildcard_of_another_depth_or_folder_does_not_stop_the_pass(kb_repo, glob: str, federation: bool) -> None:
    config = federated(glob) if federation else f"privacy:\n  shared_files_add: ['{glob}']\n"
    kb_repo.write("scout-config.yaml", config)
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) == "widgets"


@pytest.mark.parametrize("glob", ["*/*/*/*.md", "knowledge-base/s*/*/*.md", "knowledge-base/sources/*/a-*.md"])
def test_a_wildcard_at_the_depth_of_a_source_note_stops_the_pass(kb_repo, glob: str) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{glob}']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) is None


@pytest.mark.parametrize("glob", [f"{P}/*/knowledge/**-decisions.md", f"{P}/*/knowledge/**decisions*", f"{P}/**.md"])
def test_a_double_star_inside_a_file_name_counts_as_a_wildcard(kb_repo, glob: str) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{glob}']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) is None


@pytest.mark.parametrize("glob", ["drafts/**", "knowledge-base/people/*.md", f"{P}/*/README.md"])
def test_a_share_that_cant_reach_a_rebuilds_notes_does_not_stop_the_pass(kb_repo, glob: str) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{glob}']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) == "widgets"


# ----- saying the pass stopped ----------------------------------------------------------


def test_an_empty_pick_because_of_shares_says_so_on_stderr(kb_repo, capsys) -> None:
    kb_repo.write("scout-config.yaml", "privacy:\n  shared_files_add: ['knowledge-base/sources/**']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    assert cmd_structure(kb_repo.root, "owner", next_only=True).lines == [""]
    err = capsys.readouterr().err
    assert "2 failing pages" in err and "nightly KB pass stopped" in err
    assert "widgets" not in err and "gadgets" not in err


def test_a_share_skip_with_another_page_to_pick_is_silent(kb_repo, capsys) -> None:
    kb_repo.write("scout-config.yaml", f"privacy:\n  shared_files_add: ['{P}/widgets/knowledge/**']\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🔴", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    assert cmd_structure(kb_repo.root, "owner", next_only=True).lines == [
        "gadgets",
        f"commit: nightly KB pass — {P}/gadgets/gadgets.md",
    ]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "front",
    [page("widgets"), page("widgets", as_of=None, frontmatter="visibility: private\n")],
    ids=["done", "private"],
)
def test_an_empty_pick_for_any_other_reason_is_silent(kb_repo, capsys, front: str) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", front)
    assert cmd_structure(kb_repo.root, "owner", next_only=True).lines == [""]
    assert capsys.readouterr().err == ""


def test_a_trimmed_allowed_dirs_still_probes_the_folders_the_step_writes(kb_repo) -> None:
    kb_repo.write(
        "scout-config.yaml",
        f"kb_structure:\n  allowed_dirs: [knowledge]\nprivacy:\n  shared_files_add: ['{P}/widgets/archive/**']\n",
    )
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    assert picked(kb_repo.root) is None


# ----- odd subfolders can't hold the pick ----------------------------------------------


def test_an_odd_subfolder_alone_never_holds_the_pick(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🔴"))
    kb_repo.stage(f"{P}/widgets/assets/diagram.md", "tracked\n")
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    row = rows_by_name(kb_repo.root)["widgets"]
    assert row["odd_dirs"] and not row["conforms"] and not row["rebuild_target"]
    assert picked(kb_repo.root) == "gadgets"
    table = runner.invoke(cli.app, ["kb", "structure", "--repo", str(kb_repo.root)]).output
    assert any("widgets" in line and "[--next skips]" in line for line in table.splitlines())


def test_an_odd_subfolder_with_real_work_left_stays_a_target(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", as_of=None))
    kb_repo.stage(f"{P}/widgets/assets/diagram.md", "tracked\n")
    assert picked(kb_repo.root) == "widgets"


def test_a_folder_git_doesnt_track_is_not_odd(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets"))
    kb_repo.write(f"{P}/widgets/images/shot.md", "untracked\n")
    kb_repo.write(f"{P}/widgets/.obsidian/workspace.md", "untracked\n")
    row = rows_by_name(kb_repo.root)["widgets"]
    assert row["odd_dirs"] == [] and row["conforms"]


def test_a_gitignored_file_is_not_loose(kb_repo) -> None:
    kb_repo.write(".gitignore", "scratch.md\n")
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets"))
    kb_repo.write(f"{P}/widgets/scratch.md", "ignored\n")
    kb_repo.write(f"{P}/widgets/notes.md", "untracked, not ignored\n")
    assert rows_by_name(kb_repo.root)["widgets"]["loose"] == [f"{P}/widgets/notes.md"]


def test_outside_a_repo_the_folder_itself_is_what_counts(tmp_path: Path) -> None:
    (tmp_path / P / "widgets" / "assets").mkdir(parents=True)
    (tmp_path / P / "widgets" / "widgets.md").write_text(page("widgets"), encoding="utf-8")
    (tmp_path / P / "widgets" / "notes.md").write_text("n\n", encoding="utf-8")
    row = rows_by_name(tmp_path)["widgets"]
    assert row["odd_dirs"] == [f"{P}/widgets/assets"] and row["loose"] == [f"{P}/widgets/notes.md"]


def test_a_finished_rebuild_that_lost_its_as_of_does_not_jump_the_queue(kb_repo) -> None:
    kb_repo.write(f"{P}/widgets/widgets.md", page("widgets", priority="🔴", as_of=None))
    kb_repo.write(f"{P}/gadgets/gadgets.md", page("gadgets", as_of=None))
    kb_repo.write(f"{P}/gadgets/archive/gadgets-2026-10-30-pre-restructure.md", "the old page\n")
    assert not rows_by_name(kb_repo.root)["gadgets"]["resume"]
    assert picked(kb_repo.root) == "widgets"


def test_the_defaults_match_the_seeded_standard() -> None:
    template = Path(__file__).parents[3] / "templates" / "docs" / "kb-page-standard.md"
    text = template.read_text(encoding="utf-8")
    cfg = load_structure_config()
    assert "**Target: under 8 KB. Hard budget: 15 KB.**" in text
    assert (cfg.page_target_bytes, cfg.page_budget_bytes) == (8 * 1024, 15 * 1024)
    assert missing_sections(text, cfg.required_sections) == []
    for name in cfg.allowed_dirs:
        assert f"  {name}/ " in text
