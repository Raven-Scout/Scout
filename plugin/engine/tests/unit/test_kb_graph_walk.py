"""The knowledge graph walks the engine's file index, never a symlink (RelateDB Phase 1a privacy review).

``KnowledgeGraph.load`` used to walk the KB with ``Path.rglob``, which yields a
symlinked ``.md`` and walks into a symlinked folder: an entity parsed from a
file outside the vault reached every reader, ``elsewhere`` included, and
``kb query``/``kb stats`` counted one more entity than ``kb files`` lists. It
now takes its files from the index's walk (:func:`scout.kb.file_walk.notes_under`),
as ``kb files`` does: no symlink is followed, and plumbing (``.git``) is left
out. Synthetic vault only (the privacy fixture plus links made here).
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.kb import file_walk
from scout.kb.file_walk import Scope, notes_under, walk
from scout.kb.ontology import KnowledgeGraph, clear_frontmatter_cache
from scout.kb.privacy import load_policy
from tests.unit.privacy_vault_helpers import ENGINE_SCHEMA, build_privacy_vault

runner = CliRunner()
READERS = ["owner", "autonomous", "elsewhere"]
LINKS = ("outsider", "permit-link", "state-link", "broken-link", "far", "personal-link")


def _note(name: str, kind: str = "person") -> str:
    return f"---\nname: {name}\ntype: {kind}\n---\n\n{name} body.\n"


@pytest.fixture
def plain(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    return build_privacy_vault(tmp_path / "plain")


@pytest.fixture
def linked(tmp_path: Path) -> Path:
    """The fixture vault plus links out of the vault, to hidden notes, and to folders, and a note under ``.git``."""
    clear_frontmatter_cache()
    vault = build_privacy_vault(tmp_path / "linked")
    kb = vault / "knowledge-base"
    outside = tmp_path / "outside"
    (outside / "folder").mkdir(parents=True)
    (outside / "outsider.md").write_text(_note("outsider"), encoding="utf-8")
    (outside / "broken.md").write_text("---\nname: [unclosed\n---\n", encoding="utf-8")
    (outside / "folder" / "far-away.md").write_text(_note("far-away"), encoding="utf-8")
    state = vault / ".scout-state"
    state.mkdir(exist_ok=True)
    (state / "hidden.md").write_text(_note("state-secret"), encoding="utf-8")
    people = kb / "people"
    (people / "outsider.md").symlink_to(outside / "outsider.md")  # a file outside the vault
    (people / "broken-link.md").symlink_to(outside / "broken.md")  # an unparseable one outside it
    (people / "permit-link.md").symlink_to(kb / "personal" / "task-renew-permit.md")  # a private note
    (people / "state-link.md").symlink_to(state / "hidden.md")  # a plumbing note no reader lists
    (kb / "far").symlink_to(outside / "folder", target_is_directory=True)  # a folder outside the vault
    (kb / "personal-link").symlink_to(kb / "personal", target_is_directory=True)  # a folder of private notes
    (kb / ".git").mkdir()
    (kb / ".git" / "stray.md").write_text(_note("git-stray"), encoding="utf-8")
    return vault


def _graph(vault: Path, reader: str) -> KnowledgeGraph:
    return KnowledgeGraph(str(ENGINE_SCHEMA), str(vault / "knowledge-base"), reader=reader, vault=vault).load()


def _kb_json(vault: Path, *args: str, reader: str) -> Any:
    result = runner.invoke(
        app, ["kb", *args, "--repo", str(vault), "--json"], env={"SCOUT_READER": reader, "SCOUT_DATA_DIR": str(vault)}
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _through_link(path: str) -> bool:
    return any(part in {f"{n}.md" for n in LINKS} or part in LINKS or part == ".git" for part in Path(path).parts)


@pytest.mark.parametrize("reader", READERS)
def test_no_entity_or_parse_error_comes_through_a_link(plain: Path, linked: Path, reader: str) -> None:
    want = _graph(plain, reader)
    got = _graph(linked, reader)
    assert set(got.entities) == set(want.entities)
    assert not {"outsider", "far-away", "state-secret", "git-stray"} & set(got.entities)
    assert len(got.relationships) == len(want.relationships)
    assert [pe["path"] for pe in got.parse_errors] == [pe["path"] for pe in want.parse_errors]
    for name, entity in got.entities.items():
        source = Path(entity["_source_path"])
        assert not _through_link(entity["_label"]["path"]), name
        assert not _through_link(str(source)), name
        # The file read is the file labelled, inside the vault, reached without a link.
        assert source.resolve() == (linked / entity["_label"]["path"]).resolve() == source.absolute(), name
    for row in got.parse_errors:
        assert not _through_link(row["path"]) and not _through_link(row["_source_path"])


def test_the_private_note_keeps_its_own_path(linked: Path) -> None:
    """A link to a private note gives no second spelling: the entity is the real file."""
    permit = _graph(linked, "owner").entity("task-renew-permit")
    assert permit is not None
    assert permit["_label"]["path"] == "knowledge-base/personal/task-renew-permit.md"
    assert permit["_label"]["visibility"] == "private"
    assert _graph(linked, "elsewhere").entity("task-renew-permit") is None


@pytest.mark.parametrize("reader", READERS)
def test_stats_and_query_agree_with_files(linked: Path, reader: str) -> None:
    files = {r["path"] for r in _kb_json(linked, "files", reader=reader)}
    assert not any(_through_link(p) for p in files)
    rows = _kb_json(linked, "query", reader=reader)
    paths = [r["path"] for r in rows]
    assert set(paths) <= files
    assert not any(_through_link(p) for p in paths)
    assert {r["name"] for r in rows} == set(_graph(linked, reader).entities)
    stats = _kb_json(linked, "stats", reader=reader)
    assert stats["entities"] == len(rows)
    # Every entity file the reader may list is an entity row (one per file: the fixture has no duplicate names).
    entity_files = {p for p in files if p.startswith("knowledge-base/") and p in set(paths)}
    assert entity_files == set(paths)


def test_walk_refuses_a_folder_reached_through_a_link_and_plumbing(linked: Path) -> None:
    policy = load_policy(linked)
    links: list[str] = []
    assert list(walk(linked, Scope(policy), "knowledge-base/far", links=links)) == []
    assert links == ["knowledge-base/far"]
    assert notes_under(linked, policy, "knowledge-base/personal-link") == []
    assert notes_under(linked, policy, ".scout-state") == []  # plumbing
    assert notes_under(linked, policy, "knowledge-base/.git") == []
    links = []
    people = [rel for rel, _ in walk(linked, Scope(policy), "knowledge-base/people", links=links)]
    assert sorted(links) == [
        f"knowledge-base/people/{n}.md" for n in ("broken-link", "outsider", "permit-link", "state-link")
    ]
    assert not any(_through_link(p) for p in people)
    assert notes_under(linked, policy, "knowledge-base/people") == sorted(p for p in people if p.endswith(".md"))


def test_walk_skips_what_it_cant_read(plain: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A folder that is gone, or an entry that fails mid-walk, is skipped; the walk goes on."""
    policy = load_policy(plain)
    assert notes_under(plain, policy, "knowledge-base/no-such-folder") == []
    real = os.scandir

    class _Failing:
        name = "vanished.md"
        path = str(plain / "knowledge-base" / "people" / "vanished.md")

        def is_symlink(self) -> bool:
            raise OSError("gone mid-walk")

    class _Listing(contextlib.AbstractContextManager["_Listing"]):
        """``os.scandir``'s iterator, with a failing entry first."""

        def __init__(self, path: str) -> None:
            with real(path) as it:
                self.entries: list[Any] = [_Failing(), *it]

        def __iter__(self) -> Iterator[Any]:
            return iter(self.entries)

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(file_walk.os, "scandir", _Listing)
    assert notes_under(plain, policy, "knowledge-base/people") == [
        "knowledge-base/people/priya.md",
        "knowledge-base/people/sam.md",
    ]


def test_unwalked_names_what_a_listing_leaves_out(plain: Path) -> None:
    scope = Scope(load_policy(plain))
    assert scope.unwalked(".scout-cache/kb-privacy-index.json")
    assert scope.unwalked("knowledge-base/.git/HEAD")
    assert not scope.unwalked("knowledge-base/people/sam.md")
    assert not scope.unwalked(".scout-state/schedule.yaml")  # sync_allow carves it out


def test_a_kb_root_spelled_through_the_alias_still_walks(linked: Path) -> None:
    """``knowledge_base`` (the vault's own alias link) is the KB root itself, not a link inside it."""
    via_alias = KnowledgeGraph(str(ENGINE_SCHEMA), str(linked / "knowledge_base"), reader="owner").load()
    assert set(via_alias.entities) == set(_graph(linked, "owner").entities)
    for entity in via_alias.entities.values():
        assert entity["_label"]["path"].startswith("knowledge-base/")
        assert not _through_link(entity["_label"]["path"])


def test_a_listing_leaves_out_plumbing_in_any_letter_case(plain: Path) -> None:
    scope = Scope(load_policy(plain))
    assert scope.skip_dir(".Scout-Cache") and scope.skip_dir(".SCOUT-LOGS/2026")
    assert scope.skip_file(".ENV.local") and scope.skip_file(".Scout-State/other.json")
    assert not scope.skip_file(".scout-state/schedule.yaml")
    assert scope.skip_file(".scout-state/Schedule.yaml")  # the carve-out is for that spelling only
