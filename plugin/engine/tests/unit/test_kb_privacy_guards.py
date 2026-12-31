"""Small rules of the privacy policy and the outbound check that decide what leaves the vault, each held by itself."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.kb import outbound
from scout.kb.privacy import delegate_flags_on, load_policy

from .privacy_vault_helpers import build_privacy_vault


@pytest.mark.parametrize(("first", "last", "on"), [("true", "false", False), ("false", "true", True)])
def test_a_flag_written_twice_counts_as_loading_reads_it(first: str, last: str, on: bool) -> None:
    text = (
        f"privacy:\n  delegates:\n    duet:\n      include_private: {first}\n    duet:\n      include_private: {last}\n"
    )
    assert ("duet" in delegate_flags_on(text)["include_private"]) is on


@pytest.fixture(scope="module")
def vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    v = build_privacy_vault(tmp_path_factory.mktemp("guards"))
    note = v / "knowledge-base" / "projects" / "harbor-lantern.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("---\nvisibility: private\nname: Harbor Lantern\n---\nx\n", encoding="utf-8")
    return v


@pytest.mark.parametrize(
    "text",
    [
        "Harbor Lan**tern**",
        "Harbor Lan__tern__",
        "Harbor Lan~~tern~~",
        "Harbor Lan==tern==",
        "Harbor Lan`tern`",
        "Harbor Lan*tern*",
        "Harbor Lan<b>tern</b>",
        "Harbor Lan<!-- x -->tern",
        "Harbor Lan![tern](https://example.com/a.png)",
    ],
)
def test_markup_inside_a_private_name_never_hides_it(vault: Path, text: str) -> None:
    """Every mark that disappears when the message is shown, each by itself: the reader sees the name whole."""
    terms = outbound.private_terms(vault, load_policy(vault))
    assert outbound.find_mentions(f"clean\n{text}\nclean", terms, allow_markers=False) == [2]
