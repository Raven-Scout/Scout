"""``kb read`` reads a note's own file: no symlink swapped in since the path was checked, no hard link, nothing but a
regular file; and the agent text folder is the owner's alone, in every verb (``privacy.visible_to``)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scout.kb import hook_paths, privacy
from scout.kb import read as kb_read
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.read import Denied, UsageError, read_file, read_no_follow
from tests.unit.privacy_vault_helpers import build_privacy_vault

PRIYA = "knowledge-base/people/priya.md"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    return build_privacy_vault(tmp_path / "v").resolve()


def test_a_regular_note_reads_whole(vault: Path) -> None:
    assert read_no_follow(vault, PRIYA) == (vault / PRIYA).read_bytes()


def test_a_note_that_became_a_symlink_isnt_followed(vault: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET-TEXT\n")
    (vault / PRIYA).unlink()
    (vault / PRIYA).symlink_to(secret)
    with pytest.raises(OSError):
        read_no_follow(vault, PRIYA)


def test_a_folder_that_became_a_symlink_isnt_followed(vault: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "priya.md").write_text("SECRET-TEXT\n")
    people = vault / "knowledge-base" / "people"
    people.rename(tmp_path / "people-moved")
    people.symlink_to(elsewhere)
    with pytest.raises(OSError):
        read_no_follow(vault, PRIYA)


def test_a_hard_link_isnt_read(vault: Path, tmp_path: Path) -> None:
    os.link(vault / PRIYA, tmp_path / "linked.md")
    with pytest.raises(OSError, match="hard link"):
        read_no_follow(vault, PRIYA)


def test_a_fifo_isnt_read_or_waited_on(vault: Path) -> None:
    os.mkfifo(vault / "knowledge-base" / "pipe.md")
    with pytest.raises(OSError, match="regular"):
        read_no_follow(vault, "knowledge-base/pipe.md")


@pytest.mark.parametrize(("reader", "error"), [("owner", UsageError), ("elsewhere", Denied)])
def test_read_file_refuses_a_note_swapped_after_its_path_was_checked(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str, error: type[Exception]
) -> None:
    """The path is checked (normalize_rel), then the note is swapped for a symlink before it is opened."""
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET-TEXT\n")
    real = kb_read.normalize_rel

    def check_then_swap(root: Path, path: str) -> str:
        rel = real(root, path)
        (vault / PRIYA).unlink()
        (vault / PRIYA).symlink_to(secret)
        return rel

    monkeypatch.setattr(kb_read, "normalize_rel", check_then_swap)
    with pytest.raises(error) as e:
        read_file(vault, reader, PRIYA)
    assert "SECRET-TEXT" not in str(e.value)


def test_the_agent_text_prefix_is_the_protected_folder() -> None:
    assert privacy.AGENT_TEXT_PREFIX == "/".join(hook_paths.AGENT_TEXT_DIR) + "/"


@pytest.mark.parametrize(
    ("rel", "inside"),
    [
        (".scout-inbox/agents/d1/x.json", True),
        (".Scout-Inbox/Agents/d1/x.json", True),
        (".scout-inbox/agents", True),
        (".scout-inbox/agents/", True),
        (".scout-inbox/agents-old/x.json", False),
        (".scout-inbox/phone.jsonl", False),
        ("knowledge-base/people/priya.md", False),
    ],
)
def test_agent_text(rel: str, inside: bool) -> None:
    assert privacy.agent_text(rel) is inside


@pytest.mark.parametrize(("reader", "sees"), [("owner", True), ("autonomous", False), ("elsewhere", False)])
def test_only_the_owner_sees_agent_text(reader: str, sees: bool) -> None:
    label = privacy.Label(path=".scout-inbox/agents/d1/x.json", visibility="normal", visibility_source="default")
    assert privacy.visible_to(label, reader) is sees
