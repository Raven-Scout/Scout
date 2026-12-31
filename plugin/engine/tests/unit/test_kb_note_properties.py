"""Relationships read from the properties notes already have (:mod:`scout.kb.note_properties`)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from scout.errors import KBSchemaError
from scout.kb.backend import FilesBackend
from scout.kb.chain import Chain, parse_steps
from scout.kb.export_jsonl import build_property_graph
from scout.kb.note_properties import DEFAULT_NOTE_PROPERTIES, ENTITY_TYPES, link_texts
from scout.kb.ontology import KnowledgeGraph, clear_frontmatter_cache
from scout.kb.read import cmd_related, cmd_stats, cmd_traverse, load_graph

ENGINE_SCHEMA = Path(__file__).resolve().parents[2] / "scout" / "kb" / "schema.yaml"

KICKOFF = "knowledge-base/sources/2026-03/2026-03-02-orchard-kickoff.md"
REVIEW = "knowledge-base/sources/2026-03/2026-03-09-orchard-review.md"
DESIGN = "knowledge-base/projects/orchard/knowledge/orchard-design.md"


def _write(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    old = time.time() - 60  # outside the caches' racy window
    os.utime(p, (old, old))
    return p


def _entity(name: str, etype: str, extra: str = "") -> str:
    return f'---\nname: "{name}"\ntype: {etype}\n{extra}---\n# {name}\n'


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    v = tmp_path / "vault"
    _write(v, "scout-config.yaml", "{}\n")
    _write(v, "knowledge-base/people/ana-reyes.md", _entity("Ana Reyes", "person"))
    _write(v, "knowledge-base/people/ben-okafor.md", _entity("Ben Okafor", "person"))
    _write(
        v,
        "knowledge-base/projects/orchard/orchard.md",
        _entity(
            "Orchard",
            "project",
            'status: active\npriority: high\nrelationships:\n  - type: worked_on_by\n    target: "[[Ana Reyes]]"\n',
        ),
    )
    _write(
        v,
        KICKOFF,
        '---\nkind: meeting\ndate: 2026-03-02\nproject: "[[projects/orchard/orchard|Orchard]]"\n'
        'participants:\n  - "[[people/ana-reyes|Ana Reyes]]"\n  - Ben Okafor\n  - Someone Unknown\n---\n# Kickoff\n',
    )
    _write(
        v,
        REVIEW,
        '---\nkind: meeting\nproject: orchard\nparticipants: ["[[Ben Okafor]]"]\n---\n# Review\n',
    )
    _write(
        v,
        DESIGN,
        '---\ntype: project\nparent: "[[Orchard]]"\nrelated:\n  - "[[2026-03-02-orchard-kickoff]]"\n---\n# Design\n',
    )
    _write(v, "knowledge-base/topics/plain.md", "# No properties\n")
    return v


def _via(
    b: Any, start: str, *steps: str, and_: tuple[str, Sequence[str]] | None = None, **opts: Any
) -> dict[str, dict[str, Any]]:
    chains = [Chain(start, tuple(parse_steps(steps)))]
    if and_ is not None:
        chains.append(Chain(and_[0], tuple(parse_steps(and_[1]))))
    return {m["entity"]: m for m in b.via(chains, **opts)["members"]}


def _edges(g: KnowledgeGraph) -> set[tuple[str, str, str]]:
    return {(r["source"], r["type"], r["target"]) for r in g.note_relationships}


def add_hub_projects(vault: Path) -> None:
    """Seven open projects: two name Ana as working on them, four others only as related."""
    for i in range(7):
        rel = "relationships:\n  - type: worked_on_by\n    target: Ana Reyes\n" if i < 2 else ""
        extra = 'related: "[[Ana Reyes]]"\n' if 2 <= i < 6 else ""
        text = _entity(f"P{i}", "project", f"status: active\n{rel}{extra}")
        _write(vault, f"knowledge-base/projects/p{i}/p{i}.md", text)


def assert_note_property_parity(files_b: Any, relate_b: Any, reader: str) -> None:
    """Both backends give the same answers over notes and the relationships their properties say.

    The vault is the ``vault`` fixture with :func:`add_hub_projects`.
    """

    def chain(start: str, *steps: str) -> Chain:
        return Chain(start, tuple(parse_steps(steps)))

    cases: list[tuple[list[Chain], dict[str, Any]]] = [
        ([chain("Ana Reyes", "attends:meeting"), chain("Ben Okafor", "attends:meeting")], {}),
        ([chain("Orchard", "any:note")], {}),
        ([chain("Orchard", "referenced_by", "attended_by:person")], {"exclude_hubs": True}),
        ([chain("Orchard", "has_part", "relates_to", "attended_by")], {"types": ["person"]}),
        ([chain("Orchard", "any+")], {"max_depth": 4, "types": ["note", "person"]}),
        ([chain("Orchard", "any+")], {}),
        ([chain("P0", "worked_on_by:person", "works_on:project")], {"exclude_hubs": True}),
        ([chain("Orchard", "no_such_type")], {}),
    ]
    for chains, opts in cases:
        got = files_b.via(chains, **opts)
        assert relate_b.via(chains, **opts) == got, (reader, chains, opts)
        assert got["members"] or got["unknown_rel_types"], (reader, chains, opts)
    for name in ("Orchard", "Ben Okafor"):
        for opts in ({}, {"typed_walk": True}, {"all_notes": True}):
            assert relate_b.ranked_neighbors(name, **opts) == files_b.ranked_neighbors(name, **opts), (name, opts)
    assert relate_b.stats() == files_b.stats()


# ----- loading -----------------------------------------------------------------------


def test_properties_become_typed_relationships_both_ways(vault: Path) -> None:
    g = load_graph(vault, "owner")
    assert set(g.notes) == {KICKOFF, REVIEW, DESIGN}
    assert _edges(g) == {
        (KICKOFF, "attended_by", "Ana Reyes"),
        ("Ana Reyes", "attends", KICKOFF),
        (KICKOFF, "attended_by", "Ben Okafor"),
        ("Ben Okafor", "attends", KICKOFF),
        (KICKOFF, "about", "Orchard"),
        ("Orchard", "referenced_by", KICKOFF),
        (REVIEW, "attended_by", "Ben Okafor"),
        ("Ben Okafor", "attends", REVIEW),
        (REVIEW, "about", "Orchard"),
        ("Orchard", "referenced_by", REVIEW),
        (DESIGN, "part_of", "Orchard"),
        ("Orchard", "has_part", DESIGN),
        (DESIGN, "relates_to", KICKOFF),
        (KICKOFF, "relates_to", DESIGN),
    }


def test_entities_and_their_own_relationships_are_untouched(vault: Path) -> None:
    g = load_graph(vault, "owner")
    assert set(g.entities) == {"Ana Reyes", "Ben Okafor", "Orchard"}
    assert {(r["source"], r["type"], r["target"]) for r in g.relationships} == {
        ("Orchard", "worked_on_by", "Ana Reyes"),
        ("Ana Reyes", "works_on", "Orchard"),
    }
    assert [r["target"] for r in cmd_related(g, "Ana Reyes").data] == ["Orchard"]
    assert {r["entity"] for r in cmd_traverse(g, "Ana Reyes", 3, None).data} == {"Orchard"}
    # A note never answers a name lookup, and a property naming nobody is not a validation error.
    assert g.name_lookup("kickoff", types=()) == []
    assert not any("Unknown" in e["message"] or "sources/" in e["entity"] for e in g.validate())


def test_an_entitys_own_properties_count_unless_already_declared(vault: Path) -> None:
    _write(
        vault,
        "knowledge-base/events/open-day.md",
        _entity(
            "Open Day",
            "event",
            'attendees: ["[[Ana Reyes]]", "[[Ben Okafor]]"]\n'
            'relationships:\n  - type: attended_by\n    target: "[[Ana Reyes]]"\n',
        ),
    )
    g = load_graph(vault, "owner")
    got = {e for e in _edges(g) if "Open Day" in e}
    assert got == {("Open Day", "attended_by", "Ben Okafor"), ("Ben Okafor", "attends", "Open Day")}


def test_an_entity_type_on_a_note_does_not_make_it_that_type(vault: Path) -> None:
    notes = load_graph(vault, "owner").notes
    assert notes[KICKOFF]["type"] == "meeting"
    assert notes[DESIGN]["type"] == "note"  # its `type: project` would otherwise pass for a project


@pytest.mark.parametrize("schema", [None, "entity_types: {}\n", "entity_types:\n  Vendor: {}\n"])
@pytest.mark.parametrize("written", ["project", "Project", "PERSON", "vendor"])
def test_a_note_never_passes_for_an_entity_however_its_type_is_written(
    vault: Path, schema: str | None, written: str
) -> None:
    if schema is not None:
        _write(vault, "knowledge-base/ontology/schema.yaml", schema)
    if written == "vendor" and (schema is None or "Vendor" not in schema):
        pytest.skip("an ordinary kind in this vault")
    _write(vault, DESIGN, f'---\ntype: {written}\nparent: "[[Orchard]]"\n---\n# Design\n')
    b = FilesBackend(vault, "owner")
    assert DESIGN not in _via(b, "Orchard", f"any:{written}")
    assert DESIGN not in _via(b, "Orchard", "has_part", types=[written])
    assert DESIGN in _via(b, "Orchard", "any:note")


def test_an_ambiguous_stem_links_nothing_and_a_path_links_the_one_it_names(vault: Path) -> None:
    for month in ("04", "05"):
        _write(vault, f"knowledge-base/sources/2026-{month}/sync.md", "---\nkind: meeting\n---\n# Sync\n")
    _write(
        vault,
        "knowledge-base/topics/a.md",
        '---\nrelated: ["[[sync]]", "[[sources/2026-05/sync|Orchard]]"]\n---\n# A\n',
    )
    # A plain note that shares an entity's stem: the path says which one is meant.
    _write(vault, "knowledge-base/topics/orchard.md", "---\ndomain: farming\n---\n# Orchards\n")
    _write(vault, "knowledge-base/topics/b.md", '---\nparent: "[[topics/orchard]]"\n---\n# B\n')
    got = _edges(load_graph(vault, "owner"))
    assert {t for s, _, t in got if s == "knowledge-base/topics/a.md"} == {"knowledge-base/sources/2026-05/sync.md"}
    assert ("knowledge-base/topics/b.md", "part_of", "knowledge-base/topics/orchard.md") in got


@pytest.mark.parametrize("shown", ["", "|Orchard"])
def test_a_path_that_names_no_note_links_nothing(vault: Path, shown: str) -> None:
    # Not the entity that happens to share the file name, whatever words the link shows.
    _write(vault, "knowledge-base/topics/orchard.md", "# No frontmatter\n")
    _write(vault, "knowledge-base/topics/b.md", f'---\nparent: "[[topics/orchard{shown}]]"\n---\n# B\n')
    assert not {e for e in _edges(load_graph(vault, "owner")) if "knowledge-base/topics/b.md" in e}


def test_a_path_to_a_hidden_note_does_not_become_the_entity_with_its_name(vault: Path) -> None:
    _write(vault, "knowledge-base/topics/orchard.md", "---\nvisibility: private\ndomain: farming\n---\n# O\n")
    _write(vault, "knowledge-base/topics/b.md", '---\nparent: "[[topics/orchard]]"\n---\n# B\n')
    b = "knowledge-base/topics/b.md"
    assert (b, "part_of", "knowledge-base/topics/orchard.md") in _edges(load_graph(vault, "owner"))
    assert not {e for e in _edges(load_graph(vault, "elsewhere")) if b in e}


@pytest.mark.parametrize(
    ("value", "target"),
    [
        ("[[CI/CD]]", "CI/CD"),
        ("CI/CD", "CI/CD"),
        ("[[CI/CD|the pipeline]]", "CI/CD"),
        ("[[Build/Deploy]]", "CI/CD"),  # its alias
        ("[[C# port]]", "C# port"),
        ("[[C# port|the port]]", "C# port"),
        ("[[CI/CD#Setup|setup]]", "CI/CD"),  # a heading in it
        ("[[C#Notes]]", "C"),
        ("[[Ana Reyes#Role]]", "Ana Reyes"),
        ("[[other/CI/CD]]", None),
    ],
)
def test_a_name_with_a_slash_or_a_hash_is_read_whole(vault: Path, value: str, target: str | None) -> None:
    folder = "knowledge-base/ontology/entities"
    _write(vault, f"{folder}/pipeline.md", _entity("CI/CD", "technology", "aliases: [Build/Deploy]\n"))
    _write(vault, f"{folder}/c-port.md", _entity("C# port", "project"))
    _write(vault, f"{folder}/c.md", _entity("C", "technology"))
    b = "knowledge-base/topics/b.md"
    _write(vault, b, f'---\nrelated: "{value}"\n---\n# B\n')
    assert {t for s, _, t in _edges(load_graph(vault, "owner")) if s == b} == ({target} if target else set())


def test_archived_snapshots_stay_out(vault: Path) -> None:
    rel = "knowledge-base/projects/orchard/archive/orchard-2026-01-01.md"
    _write(vault, rel, '---\nparent: "[[Orchard]]"\n---\n# Old\n')
    assert rel not in load_graph(vault, "owner").notes


@pytest.mark.parametrize(
    ("value", "texts"),
    [
        ("[[a|A]]", ["a|A"]),
        ("[[a]], [[b]]", ["a", "b"]),
        ("Ana Reyes", ["Ana Reyes"]),
        ([["Ana Reyes"]], ["Ana Reyes"]),  # an unquoted [[Ana Reyes]] parses as a list in a list
        ([["Reyes", "Ana"]], ["Reyes, Ana"]),
        (["[[a]]", 7, None, {"x": "[[b]]"}, "  "], ["a"]),
        (7, []),
        (None, []),
    ],
)
def test_link_texts(value: Any, texts: list[str]) -> None:
    assert link_texts(value) == texts


# ----- the schema's own mapping --------------------------------------------------------


def _schema(vault: Path, note_properties: str) -> None:
    text = ENGINE_SCHEMA.read_text(encoding="utf-8")
    _write(vault, "knowledge-base/ontology/schema.yaml", f"{text}\ngraph:\n  note_properties: {note_properties}\n")


def test_a_vault_can_name_its_own_properties_or_turn_them_off(vault: Path) -> None:
    before = load_graph(vault, "owner")  # fills the caches under the default mapping
    assert before.note_relationships
    _schema(vault, "{date: mentions, project: feeds}")
    assert {r["type"] for r in load_graph(vault, "owner").note_relationships} == {"feeds", "fed_by"}
    _schema(vault, "{}")
    off = load_graph(vault, "owner")
    assert (off.notes, off.note_relationships) == ({}, [])
    _schema(vault, "{participants: attended_by}")
    assert {r["type"] for r in load_graph(vault, "owner").note_relationships} == {"attended_by", "attends"}


def test_a_relationship_type_the_schema_does_not_know_has_no_inverse(vault: Path) -> None:
    _schema(vault, "{project: sprouts_from}")
    assert {r["type"] for r in load_graph(vault, "owner").note_relationships} == {"sprouts_from"}


@pytest.mark.parametrize("bad", ["[project]", "{project: [about]}", "{project: ''}", "7"])
def test_a_malformed_mapping_is_a_schema_error(vault: Path, bad: str) -> None:
    _schema(vault, bad)
    with pytest.raises(KBSchemaError, match="note_properties"):
        load_graph(vault, "owner")


def test_the_packaged_schema_knows_every_default_type() -> None:
    import yaml

    schema = yaml.safe_load(ENGINE_SCHEMA.read_text(encoding="utf-8"))
    assert set(schema["entity_types"]) == ENTITY_TYPES
    types = schema["relationship_types"]
    for rel in DEFAULT_NOTE_PROPERTIES.values():
        assert types[types[rel]["inverse"]]["inverse"] == rel


def test_an_older_vault_schema_still_gets_the_default_inverses(vault: Path) -> None:
    _write(vault, "knowledge-base/ontology/schema.yaml", "entity_types: {}\nrelationship_types: {}\n")
    assert ("Orchard", "has_part", DESIGN) in _edges(load_graph(vault, "owner"))


@pytest.mark.parametrize(
    "block", ["", "relationship_types:\n", "relationship_types: []\n", "relationship_types:\n  about: x\n"]
)
def test_a_schema_without_usable_relationship_types_still_loads(vault: Path, block: str) -> None:
    _write(vault, "knowledge-base/ontology/schema.yaml", "entity_types: {}\n" + block)
    assert (KICKOFF, "about", "Orchard") in _edges(load_graph(vault, "owner"))


def test_an_entity_whose_name_is_a_date_stays_out_of_these_relationships(vault: Path) -> None:
    text = '---\nname: 2026-10-05\ntype: event\nproject: "[[Orchard]]"\n---\n# Day\n'
    _write(vault, "knowledge-base/ontology/entities/day.md", text)
    _write(vault, "knowledge-base/topics/b.md", '---\nrelated: ["[[day]]", "[[Orchard]]"]\n---\n# B\n')
    g = load_graph(vault, "owner")
    assert all(isinstance(end, str) for s, _, t in _edges(g) for end in (s, t))
    assert KICKOFF in _via(FilesBackend(vault, "owner"), "Orchard", "referenced_by")


@pytest.mark.parametrize("head", ["name: Pear\ntype: project\n", "kind: meeting\n"])
def test_the_graphs_own_key_in_a_note_is_ignored(vault: Path, head: str) -> None:
    _write(vault, "knowledge-base/topics/odd.md", f"---\n{head}__scout_note__: {{}}\n---\n# Odd\n")
    for _ in range(2):  # parsed, then from the caches
        g = load_graph(vault, "owner")
        assert ("Pear" in g.entities) == ("name" in head)
        assert ("knowledge-base/topics/odd.md" in g.notes) == ("kind" in head)


# ----- caches ---------------------------------------------------------------------------


def test_every_way_of_loading_gives_the_same_graph(vault: Path) -> None:
    schema, kb = str(ENGINE_SCHEMA), str(vault / "knowledge-base")

    def shape(g: KnowledgeGraph) -> tuple[Any, Any]:
        return g.notes, g.note_relationships

    clear_frontmatter_cache()
    cold = shape(KnowledgeGraph(schema, kb, vault=vault).load())
    warm = shape(KnowledgeGraph(schema, kb, vault=vault).load())  # the per-process cache
    assert cold[0] and cold == warm
    for _ in range(4):  # the privacy index, then the owner's stored graph
        assert shape(load_graph(vault, "owner")) == cold
        assert shape(load_graph(vault, "autonomous")) == cold


def test_an_edited_property_is_seen(vault: Path) -> None:
    load_graph(vault, "owner")
    _write(vault, REVIEW, '---\nkind: meeting\nparticipants: ["[[Ana Reyes]]"]\n---\n# Review, corrected\n')
    got = {(t, d) for s, t, d in _edges(load_graph(vault, "owner")) if s == REVIEW}
    assert got == {("attended_by", "Ana Reyes")}


# ----- privacy ---------------------------------------------------------------------------


def test_a_reader_gets_no_hidden_note_and_no_edge_to_one(vault: Path) -> None:
    secret = "knowledge-base/sources/2026-03/2026-03-20-secret.md"
    _write(
        vault,
        secret,
        '---\nkind: meeting\nvisibility: private\nproject: "[[Orchard]]"\nparticipants: ["[[Ana Reyes]]"]\n---\n# S\n',
    )
    _write(vault, "knowledge-base/topics/c.md", '---\nrelated: ["[[2026-03-20-secret]]"]\n---\n# C\n')
    owner = load_graph(vault, "owner")
    assert owner.notes[secret]["_label"]["visibility"] == "private"
    for reader in ("elsewhere", "delegate:helper", "agent:x"):
        g = load_graph(vault, reader)
        assert "secret" not in json.dumps([g.notes, g.note_relationships], default=str), reader
        pg = build_property_graph(vault, reader, graph=g)
        assert "secret" not in json.dumps([pg.nodes, pg.edges], default=str), reader


def test_an_agents_unaccepted_note_makes_no_relationships(vault: Path) -> None:
    rel = "knowledge-base/from-agents/helper/claim.md"
    _write(vault, rel, '---\nproject: "[[Orchard]]"\n---\n# Claim\n')
    for reader in ("owner", "autonomous"):
        g = load_graph(vault, reader)
        assert rel not in g.notes and not any(rel in e for e in _edges(g))


# ----- what reads it ----------------------------------------------------------------------


def test_via_answers_which_meetings_two_people_both_attended(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    both = _via(b, "Ana Reyes", "attends:meeting", and_=("Ben Okafor", ["attends:meeting"]))
    assert set(both) == {KICKOFF}
    assert both[KICKOFF]["type"] == "meeting" and both[KICKOFF]["label"]["path"] == KICKOFF
    assert set(_via(b, "Orchard", "referenced_by:meeting", "attended_by:person")) == {"Ana Reyes", "Ben Okafor"}
    assert set(_via(b, "Orchard", "any:note")) == {KICKOFF, REVIEW, DESIGN}  # `note` is every such note
    assert set(_via(b, "Orchard", "any", types=["note"])) == {KICKOFF, REVIEW, DESIGN}


def test_via_between_entities_answers_as_before(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    assert set(_via(b, "Orchard", "any:person")) == {"Ana Reyes"}
    assert set(_via(b, "Orchard", "any:project")) == set()


def test_a_step_with_no_type_or_relationship_lands_on_entities_only(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    assert set(_via(b, "Orchard", "any")) == {"Ana Reyes"}
    # `any+` passes through the meeting to who was there, without returning it.
    assert set(_via(b, "Orchard", "any+")) == {"Ana Reyes", "Ben Okafor"}
    # Naming the relationship, or a type, asks for the notes.
    assert set(_via(b, "Orchard", "referenced_by")) == {KICKOFF, REVIEW}
    assert set(_via(b, "Orchard", "any+", types=["meeting"])) == {KICKOFF, REVIEW}


def test_a_hub_is_counted_from_declared_relationships_only(vault: Path) -> None:
    add_hub_projects(vault)
    b = FilesBackend(vault, "owner")
    assert set(_via(b, "P0", "worked_on_by:person", "works_on:project", exclude_hubs=True)) == {"P1", "Orchard"}


def test_the_export_and_the_ranked_walk_carry_them_as_typed(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    pg = build_property_graph(vault, "owner")
    from_props = [e for e in pg.edges if e["props"].get("origin") == "property"]
    assert {(e["src"], e["type"], e["dst"]) for e in from_props} >= {
        (KICKOFF, "ABOUT", "knowledge-base/projects/orchard/orchard.md"),
        (DESIGN, "RELATES_TO", KICKOFF),
    }
    assert pg.meta["property_edges"] == len(from_props) == 14
    assert pg.nodes[KICKOFF]["props"]["note_type"] == "meeting"
    assert pg.meta["ontology_edges"] == 2
    rows = {r["path"]: r for r in b.ranked_neighbors("Ben Okafor", typed_walk=True)}
    assert {KICKOFF, REVIEW} <= set(rows)


def test_stats_say_how_many_notes_and_relationships_came_from_properties(vault: Path) -> None:
    out = cmd_stats(load_graph(vault, "owner"))
    assert (out.data["entities"], out.data["relationships"]) == (3, 2)
    assert (out.data["notes"], out.data["note_relationships"]) == (3, 14)
    assert "From note properties: 3 notes, 14 relationships" in out.lines
