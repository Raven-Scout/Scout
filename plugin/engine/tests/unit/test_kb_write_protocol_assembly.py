"""The write protocol must land in every assembled brain (SKILL/DREAMING/RESEARCH)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.action_items.precommit import SECTION_ORDER
from scout.kb.ontology import KnowledgeGraph
from scout.scripts.bootstrap import BootstrapConfig, _assemble

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
SCHEMA = PLUGIN_ROOT / "engine" / "scout" / "kb" / "schema.yaml"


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


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING", "RESEARCH", "RESPOND"])
def test_every_brain_says_how_to_write_the_properties_the_graph_reads(kind: str, tmp_path: Path) -> None:
    """A participant with a role in the same item, or a plain name for someone who has a note, links nobody."""
    text = _assemble(_cfg(tmp_path / "Scout"), kind)
    section = text[text.index("### Properties that link a note") :]
    section = section[: section.index("### Rules")]
    for prop in ("participants", "project", "parent", "related"):
        assert f"**`{prop}`**" in section
    assert '"[[people/<slug>|<Full Name>]]"' in section
    assert "nothing else in the item" in section
    assert 'scoutctl kb name-lookup "<Full Name>"` shows an `[exact]` match' in section
    assert "Unsure who it is, or the `[exact]` match is someone else? Leave them out" in section
    assert "and no `[fuzzy]` match is them? Create the entity file" in section
    assert "Leave out a property" in section
    assert "That index needs frontmatter too (`kind: index`)" in section


def test_notes_written_the_way_the_protocol_says_are_linked(tmp_path: Path) -> None:
    """Each form the section gives, read by the graph itself; an index with no frontmatter would drop ``parent``."""
    kb = tmp_path / "knowledge-base"
    notes = {
        "people/ada-example.md": "---\nname: Ada Example\ntype: person\n---\n",
        "people/bo-sample.md": "---\nname: Bo Sample\ntype: person\n---\n",
        "projects/orchard/orchard.md": "---\nname: Orchard\ntype: project\n---\n",
        "topics/fruit/fruit.md": "---\nkind: index\n---\n# Fruit\n",
        "topics/fruit/apples.md": (
            '---\ndomain: fruit\nparent: "[[topics/fruit/fruit]]"\nproject:\n  - "[[projects/orchard/orchard]]"\n'
            'related:\n  - "[[sources/2026-03/2026-03-08-kickoff]]"\n---\n'
        ),
        "sources/2026-03/2026-03-08-kickoff.md": (
            '---\nkind: meeting\ndate: 2026-03-08\nparticipants:\n  - "[[people/ada-example|Ada Example]]"\n'
            '  - Bo Sample\n  - Nobody Known\nproject: "[[projects/orchard/orchard]]"\n---\n'
        ),
    }
    for rel, text in notes.items():
        (kb / rel).parent.mkdir(parents=True, exist_ok=True)
        (kb / rel).write_text(text, encoding="utf-8")
    graph = KnowledgeGraph(str(SCHEMA), str(kb), vault=tmp_path).load()
    topic, source = "knowledge-base/topics/fruit/apples.md", "knowledge-base/sources/2026-03/2026-03-08-kickoff.md"
    links = {(r["source"], r["type"], r["target"]) for r in graph.note_relationships}
    assert {link for link in links if link[1] in {"attended_by", "about", "part_of"}} == {
        (source, "attended_by", "Ada Example"),
        (source, "attended_by", "Bo Sample"),
        (source, "about", "Orchard"),
        (topic, "about", "Orchard"),
        (topic, "part_of", "knowledge-base/topics/fruit/fruit.md"),
    }
    assert (topic, "relates_to", source) in links


@pytest.mark.parametrize("plain", ["Ben Example", "Alex", "Alex Example", "Lex Example"])
def test_why_the_protocol_wants_an_exact_match_and_leaves_an_unsure_name_out(plain: str, tmp_path: Path) -> None:
    """A surname alone is a fuzzy match, so "a match was found" isn't enough; a plain name that is on file links."""
    kb = tmp_path / "knowledge-base"
    source = "knowledge-base/sources/2026-03/2026-03-08-kickoff.md"
    notes = {
        "people/alex-example.md": "---\nname: Alex Example\ntype: person\naliases: [Alex, Lex Example]\n---\n",
        "sources/2026-03/2026-03-08-kickoff.md": f"---\nkind: meeting\nparticipants:\n  - {plain}\n---\n",
    }
    for rel, text in notes.items():
        (kb / rel).parent.mkdir(parents=True, exist_ok=True)
        (kb / rel).write_text(text, encoding="utf-8")
    graph = KnowledgeGraph(str(SCHEMA), str(kb), vault=tmp_path).load()

    other, known = graph.name_lookup("Ben Example"), graph.name_lookup("Alex Example")
    assert [(c["name"], c["match_strength"]) for c in other] == [("Alex Example", "fuzzy")]
    assert [(c["name"], c["match_strength"]) for c in known] == [("Alex Example", "exact")]
    attended = [(r["source"], r["target"]) for r in graph.note_relationships if r["type"] == "attended_by"]
    assert attended == ([] if plain == "Ben Example" else [(source, "Alex Example")])
