"""The project catalogue: important pages, repo links and visibility (kb usage, part 4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.kb.usage.catalogue import Catalogue, catalogue, norm_name

ATLAS = "knowledge-base/projects/atlas/atlas.md"
BEACON = "knowledge-base/projects/beacon/beacon.md"
CEDAR = "knowledge-base/projects/cedar/cedar.md"
RUNBOOK = "knowledge-base/projects/cedar/knowledge/runbook.md"
DELTA = "knowledge-base/projects/delta/delta.md"
ECHO = "knowledge-base/projects/echo/echo.md"
BROKEN = "knowledge-base/projects/foxtrot/foxtrot.md"
LOOSE = "knowledge-base/projects/atlas/notes.md"


def _page(vault: Path, rel: str, front: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}\n---\n# Page\n", encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    _page(
        tmp_path,
        ATLAS,
        "name: Atlas API\ntype: project\npriority: 🔴\naliases: [atlas-core, Atlas_Old]\nrepo: atlas-api",
    )
    _page(tmp_path, BEACON, "name: beacon\ntype: project\npriority: 🟡\nvisibility: private\nrepo: []")
    _page(
        tmp_path,
        CEDAR,
        "name: cedar\ntype: project\npriority: 🟢\nrepo: [cedar-web, '~/src/example-org/cedar', '  ', 7]",
    )
    _page(tmp_path, RUNBOOK, "name: runbook\nimportant: true")
    _page(tmp_path, DELTA, "name: delta\npriority: 🔴\nimportant: false")
    _page(tmp_path, ECHO, "name: [oops]\npriority: [x]\nimportant: yes please\naliases: echo-one\nrepo: 5")
    (tmp_path / BROKEN).parent.mkdir(parents=True)
    (tmp_path / BROKEN).write_text("---\nname: [unclosed\n---\n", encoding="utf-8")
    _page(tmp_path, LOOSE, "priority: 🔴")  # not a front page
    return tmp_path


@pytest.fixture
def cat(vault: Path) -> Catalogue:
    return catalogue(vault, "owner")


def test_red_and_yellow_front_pages_are_important(cat: Catalogue) -> None:
    assert {ATLAS, BEACON} <= cat.important


def test_green_front_page_is_not_important(cat: Catalogue) -> None:
    assert CEDAR not in cat.important and not cat.projects["cedar"].important


def test_important_true_on_any_note(cat: Catalogue) -> None:
    assert RUNBOOK in cat.important
    assert "runbook" not in cat.projects


def test_important_false_opts_a_front_page_out(cat: Catalogue) -> None:
    assert DELTA not in cat.important and not cat.projects["delta"].important


def test_priority_on_a_loose_note_is_not_important(cat: Catalogue) -> None:
    assert LOOSE not in cat.important and LOOSE in cat.visible


def test_repo_string_list_and_empty(cat: Catalogue) -> None:
    assert cat.projects["atlas"].repos == ("atlas-api",)
    assert cat.projects["beacon"].repos == ()
    assert cat.projects["cedar"].repos == ("cedar-web", "~/src/example-org/cedar")
    assert cat.projects["delta"].repos is None


def test_names_and_aliases(cat: Catalogue) -> None:
    atlas = cat.projects["atlas"]
    assert (atlas.slug, atlas.front, atlas.name, atlas.aliases) == (
        "atlas",
        ATLAS,
        "Atlas API",
        ("atlas-core", "Atlas_Old"),
    )
    assert atlas.important


def test_malformed_values_count_as_absent(cat: Catalogue) -> None:
    echo = cat.projects["echo"]
    assert (echo.name, echo.aliases, echo.repos, echo.important) == (None, (), None, False)
    assert ECHO not in cat.important


def test_unparseable_front_matter_still_lists_the_page(cat: Catalogue) -> None:
    assert cat.projects["foxtrot"].name is None
    assert BROKEN in cat.visible and BROKEN not in cat.important


def test_hidden_page_absent_for_a_reader_that_cannot_see_it(vault: Path) -> None:
    # `owner` and `autonomous` see every file, private ones included; `elsewhere` sees normal ones only.
    hidden = catalogue(vault, "elsewhere")
    assert BEACON not in hidden.important and BEACON not in hidden.visible
    assert "beacon" not in hidden.projects
    assert ATLAS in hidden.important


@pytest.mark.parametrize("reader", ["owner", "autonomous"])
def test_full_readers_see_the_private_page(vault: Path, reader: str) -> None:
    seen = catalogue(vault, reader)
    assert BEACON in seen.visible and BEACON in seen.important and "beacon" in seen.projects


def test_a_reader_that_sees_nothing_gets_an_empty_catalogue(vault: Path) -> None:
    empty = catalogue(vault, "agent:person:priya@example.com")
    assert (empty.projects, empty.important, empty.visible) == ({}, frozenset(), frozenset())


def test_fronts_only_reads_just_the_project_front_pages(vault: Path, cat: Catalogue) -> None:
    fronts = catalogue(vault, "owner", fronts_only=True)
    assert fronts.projects == cat.projects
    assert RUNBOOK not in fronts.visible and ATLAS in fronts.visible
    assert all(len(Path(rel).parts) == 4 for rel in fronts.visible)  # <projects_dir>/*/*.md only
    assert RUNBOOK not in fronts.important


def test_norm_name() -> None:
    assert norm_name("Atlas_API  v2") == "atlas-api-v2"
    assert norm_name("a--b__c - d") == "a-b-c-d"
