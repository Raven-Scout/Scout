"""``kb structure`` walks a project folder as the engine's file index does: never through a symlink.

A trim never moves detail into a linked note (the move would land in the link's
target, maybe outside the vault), a rebuild never runs over a folder holding a
linked note or folder (it could read or write the target, which no label here
covers: it falls back to a trim), and a linked project folder is not a project.
Synthetic vaults only.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.kb.structure import cmd_structure, structure_rows
from tests.unit.test_kb_structure_next import PRIVATE_NOTE, P, page
from tests.unit.test_kb_structure_trim import FRONT, federated, rows_by_name

K = f"{P}/widgets/knowledge"


@pytest.fixture(autouse=True)
def _no_nightly_size_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """17 KB pages as rebuild targets, as in test_kb_structure_trim.py: lift the nightly size cap."""
    from scout.kb import structure

    monkeypatch.setattr(structure, "NIGHTLY_MAX_BYTES", 10**9)


def _outside(tmp_path: Path, name: str, text: str) -> Path:
    out = tmp_path / "outside"
    out.mkdir(exist_ok=True)
    target = out / name
    target.write_text(text, encoding="utf-8")
    return target


def test_a_trim_never_moves_detail_into_a_linked_note(kb_repo, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    kb_repo.write("scout-config.yaml", federated(f"{P}/widgets/widgets.md"))
    kb_repo.write(FRONT, page("widgets", extra="x" * 17000))
    kb_repo.write(f"{K}/widgets-history.md", "---\nname: history\n---\nolder detail\n")
    kb_repo.write(f"{K}/widgets-private.md", PRIVATE_NOTE)
    (kb_repo.root / K / "widgets-elsewhere.md").symlink_to(_outside(tmp_path, "far.md", "unshared detail\n"))
    (kb_repo.root / K / "widgets-again.md").symlink_to(kb_repo.root / K / "widgets-history.md")
    out = cmd_structure(kb_repo.root, "owner", next_only=True)
    assert out.data["mode"] == "trim"
    assert out.data["move_to"] == [f"{K}/widgets-history.md", f"{K}/widgets-private.md"]


def test_a_shared_page_beside_a_link_is_trimmed_not_rebuilt(kb_repo, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """``checked`` rebuilds this page (test_kb_structure_trim.py); a link in its folder makes it a trim."""
    kb_repo.write("scout-config.yaml", federated(f"{P}/widgets/**", edits=""))
    kb_repo.write(FRONT, page("widgets", extra="x" * 17000))
    assert not rows_by_name(kb_repo.root)["widgets"]["trim_only"]
    (kb_repo.root / K).mkdir(parents=True)
    (kb_repo.root / K / "widgets-far.md").symlink_to(_outside(tmp_path, "far.md", PRIVATE_NOTE))
    row = rows_by_name(kb_repo.root)["widgets"]
    assert row["trim_only"] and row["rebuild_target"]


def test_an_unshared_page_beside_a_linked_note_or_folder_is_not_rebuilt(kb_repo, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """An unshared page has no trim to fall back to: it is held back, as when a rebuild could write into a share."""
    kb_repo.write(FRONT, page("widgets", extra="x" * 17000))
    row = rows_by_name(kb_repo.root)["widgets"]
    assert row["rebuild_target"] and not row["share_blocked"]
    # A linked image is no note: a rebuild writes none through it.
    (kb_repo.root / P / "widgets" / "diagram.png").symlink_to(_outside(tmp_path, "diagram.png", "png"))
    row = rows_by_name(kb_repo.root)["widgets"]
    assert row["rebuild_target"] and not row["share_blocked"]
    (kb_repo.root / P / "widgets" / "knowledge").symlink_to(tmp_path / "outside", target_is_directory=True)
    row = rows_by_name(kb_repo.root)["widgets"]
    assert not row["rebuild_target"] and not row["trim_only"] and row["share_blocked"]


def test_a_linked_project_folder_is_not_a_project(kb_repo, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    kb_repo.write(FRONT, page("widgets"))
    far = tmp_path / "far-project"
    far.mkdir()
    (far / "gadgets.md").write_text(page("gadgets"), encoding="utf-8")
    (kb_repo.root / P / "gadgets").symlink_to(far, target_is_directory=True)
    # A real folder whose front page is a link isn't one either.
    (kb_repo.root / P / "doodads").mkdir()
    (kb_repo.root / P / "doodads" / "doodads.md").symlink_to(_outside(tmp_path, "doodads.md", page("doodads")))
    assert [r["project"] for r in structure_rows(kb_repo.root)] == ["widgets"]
