"""The write protocol must land in every assembled brain (SKILL/DREAMING/RESEARCH)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.action_items.precommit import SECTION_ORDER
from scout.scripts.bootstrap import BootstrapConfig, _assemble

PLUGIN_ROOT = Path(__file__).resolve().parents[3]


def _cfg(tmp_path: Path) -> BootstrapConfig:
    return BootstrapConfig(
        vault=tmp_path / "Scout",
        plugin_root=PLUGIN_ROOT,
        instance_name="Scout",
        instance_name_lower="scout",
        user_name="Sam",
        user_email="sam@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version="0.0.0",
        enabled_connectors=set(),
        connector_inputs={},
        skip_jobs=True,
    )


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING", "RESEARCH"])
def test_write_protocol_in_every_brain(kind: str, tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path), kind)
    assert "KB WRITE PROTOCOL" in text
    assert "knowledge-base/topics/" in text and "knowledge-base/sources/" in text


def test_dreaming_has_shrink_pass(tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path), "DREAMING")
    assert "Step 2a-shrink" in text and "scoutctl kb structure --next" in text


def test_shrink_pass_never_targets_daily_files_or_legacy_session_log(tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path), "DREAMING")
    shrink = text[text.index("Step 2a-shrink") : text.index("### Step 2b")]
    assert "Only a project page is a target" in shrink
    assert "Never rebuild a daily action-items file" in shrink
    assert "`knowledge-base/session-log.md`" in shrink


def test_dreaming_session_log_row_is_one_line(tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path), "DREAMING")
    assert "| Date | Time | Mode | Summary |" not in text


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING", "RESEARCH"])
def test_no_stale_recent_sessions_references(kind: str, tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path), kind)
    assert "Recent Sessions table in `knowledge-base.md`" not in text
    assert "`knowledge-base.md` Recent Sessions" not in text


def test_digest_stays_a_capped_section_in_the_daily_file(tmp_path: Path) -> None:
    """The apps build their Digest view from a `📋` H2 in the daily file (spec goal 4)."""
    for kind in ("SKILL", "DREAMING"):
        text = _assemble(_cfg(tmp_path), kind)
        assert "action-items/digests/" not in text
        assert "## 📋 Scout Digest — " in text
        assert "bottom of today's action-items file" in text
        assert "6 KB" in text
    # The fixed section order is the file-format template (#931), and the `layout` pre-commit check enforces it.
    skill = _assemble(_cfg(tmp_path), "SKILL")
    template = skill[skill.index("Its fixed sections, in this order") :].split("\n```\n", 1)[0]
    assert template.index("\n## 📋 Scout Digest — ") < template.index("\n## 🪵 Run notes")
    order = [name for _, name in SECTION_ORDER]
    assert order.index("📋 Scout Digest") == len(order) - 2 and order[-1].startswith("🪵 Run notes")


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING", "RESEARCH"])
def test_action_items_have_context_notes(kind: str, tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path), kind)
    assert "action-items/context/<TAG>.md" in text


def test_briefing_writes_context_to_the_note(tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path), "SKILL")
    assert "Context lives in the item's own note" in text
    assert "write or update the topic/project note and link it" not in text
    assert "a re-tag renames the note" in text.lower()


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING", "RESEARCH"])
def test_every_brain_says_how_to_write_the_properties_the_graph_reads(kind: str, tmp_path: Path) -> None:
    """A participant with a role in the same item, or a plain name for someone who has a note, links nobody."""
    text = _assemble(_cfg(tmp_path / "Scout"), kind)
    section = text[text.index("### Properties that link a note") :]
    section = section[: section.index("### Rules")]
    for prop in ("participants", "project", "parent", "related"):
        assert f"**`{prop}`**" in section
    assert '"[[people/<slug>|<Full Name>]]"' in section
    assert "nothing else in the item" in section
    assert "scoutctl kb name-lookup" in section
    assert "Leave out a property" in section
