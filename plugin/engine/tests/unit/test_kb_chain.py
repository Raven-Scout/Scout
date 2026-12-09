"""``kb via`` (#970): typed relationship chains return exact sets, with evidence.

The expected sets come from an independent computation, the rules of the Track S eval's computed-family
gold builder (``build_computed_items`` on #896's branch) restated here over ``KnowledgeGraph.relationships``:
a project's people are the people with any typed edge to it, a hub is a person on more than
``max(4, ¼ × open projects)`` open projects, and a slip reaches what ``dependency_of``/``blocks`` lead to
(or ``depends_on``/``blocked_by`` lead from) within four hops. Names are stand-ins.
"""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from scout.cli import app, delegate_write_refusal
from scout.kb.backend import FilesBackend
from scout.kb.chain import (
    Chain,
    ChainError,
    default_hub_cutoff,
    is_open,
    parse_step,
    parse_steps,
    status_matches,
)
from scout.kb.ontology import KnowledgeGraph, clear_frontmatter_cache
from scout.kb.raw_read import raw_kb_read
from scout.kb.read import UsageError, load_graph, resolve_entity_name, split_via_args

ENGINE_SCHEMA = Path(__file__).resolve().parent.parent.parent / "scout" / "kb" / "schema.yaml"
runner = CliRunner()


def _write(vault: Path, rel: str, text: str) -> None:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _note(name: str, etype: str, rels: Sequence[tuple[str, str]] = (), **props: str) -> str:
    lines = ["---", f"name: {name}", f"type: {etype}", *(f"{k}: {v}" for k, v in props.items())]
    if rels:
        lines.append("relationships:")
        for rtype, target in rels:
            lines += [f"  - type: {rtype}", f"    target: {target}"]
    return "\n".join([*lines, "---", f"# {name}", ""])


def build_chain_vault(vault: Path) -> Path:
    """Seven open projects and one archived; Alex (the owner) is on five of them, so a hub at the default
    cutoff (4). Noor reaches Atlas and Garnet only through edges the projects declare (inverses)."""
    clear_frontmatter_cache()
    _write(vault, "scout-config.yaml", "schema_version: 1\n")
    _write(vault, "knowledge-base/ontology/schema.yaml", ENGINE_SCHEMA.read_text(encoding="utf-8"))
    projects = {
        "atlas": _note(
            "Atlas Rollout", "project", [("owned_by", "Noor"), ("depends_on", "Harbor Upgrade")], status="active"
        ),
        "beacon": _note("Beacon Pilot", "project", [("blocked_by", "Wire gateway")], status="active"),
        "cedar": _note("Cedar Migration", "project", [("depends_on", "Atlas Rollout")], status="planning"),
        "delta": _note("Delta Archive", "project", [("depends_on", "Atlas Rollout")], status="archived"),
        "ember": _note("Ember Audit", "project", [("depends_on", "Beacon Pilot")], status="active"),
        "fjord": _note("Fjord Launch", "project", [("depends_on", "Ember Audit")]),
        "garnet": _note("Garnet Study", "project", [("worked_on_by", "Noor")], status="Active"),
        "harbor": _note("Harbor Upgrade", "project", status="active"),
    }
    for slug, text in projects.items():
        _write(vault, f"knowledge-base/projects/{slug}/{slug}.md", text)
    people = {
        "alex": _note(
            "Alex",
            "person",
            [("works_on", p) for p in ("Atlas Rollout", "Beacon Pilot", "Cedar Migration", "Ember Audit")]
            + [("owner_of", "Fjord Launch")],
        ),
        "priya": _note(
            "Priya",
            "person",
            [("works_on", "Atlas Rollout"), ("works_on", "Beacon Pilot"), ("owner_of", "Delta Archive")],
        ),
        "sam": _note(
            "Sam", "person", [("works_on", "Atlas Rollout"), ("works_on", "Cedar Migration")], visibility="private"
        ),
        "kim": _note("Kim", "person", [("works_on", "Ember Audit"), ("works_on", "Fjord Launch")]),
        "noor": _note("Noor", "person", aliases="[Noor Haddad]"),
    }
    for slug, text in people.items():
        _write(vault, f"knowledge-base/people/{slug}.md", text)
    tasks = {
        "wire-gateway": _note("Wire gateway", "task", [("depends_on", "Atlas Rollout")], status="open"),
        "old-cleanup": _note("Old cleanup", "task", [("depends_on", "Atlas Rollout")], status="done"),
        # Both wait on a spec no note describes: a full reader's walk passes through the dangling name.
        "ghost": _note("Ghost task", "task", [("depends_on", "Unwritten Spec")]),
        "spec-follow-up": _note("Spec follow-up", "task", [("depends_on", "Unwritten Spec")]),
    }
    for slug, text in tasks.items():
        _write(vault, f"knowledge-base/tasks/{slug}.md", text)
    return vault


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return build_chain_vault(tmp_path / "vault")


# ----- the independent oracle (Track S's computed-family rules) ------------------------------------------

_DONE = re.compile(r"(?i)\b(done|archived|complete|completed|closed|cancel+ed|retired)\b")
_DEP_OUT = {"dependency_of", "blocks"}
_DEP_IN = {"depends_on", "blocked_by"}


def _oracle(g: KnowledgeGraph) -> dict[str, Any]:
    ents = {n: (str(e.get("type") or ""), str(e.get("status") or "")) for n, e in g.entities.items()}
    people_of: dict[str, set[str]] = {}
    for r in g.relationships:
        a, b = ents.get(r["source"]), ents.get(r["target"])
        if a and b and a[0] == "person" and b[0] == "project":
            people_of.setdefault(r["target"], set()).add(r["source"])
    active = {n for n, (t, s) in ents.items() if t == "project" and not _DONE.search(s)}
    cutoff = max(4, int(0.25 * len(active)))
    degree: dict[str, int] = {}
    for proj, ppl in people_of.items():
        if proj in active:
            for person in ppl:
                degree[person] = degree.get(person, 0) + 1
    hubs = {p for p, n in degree.items() if n > cutoff}

    def affected(start: str, max_hops: int = 4) -> dict[str, int]:
        out: dict[str, set[str]] = {}
        for r in g.relationships:
            if r["type"] in _DEP_OUT:
                out.setdefault(r["source"], set()).add(r["target"])
            elif r["type"] in _DEP_IN:
                out.setdefault(r["target"], set()).add(r["source"])
        dist = {start: 0}
        q = deque([start])
        while q:
            cur = q.popleft()
            if dist[cur] >= max_hops:
                continue
            for nxt in sorted(out.get(cur, ())):
                if nxt not in dist:
                    dist[nxt] = dist[cur] + 1
                    q.append(nxt)
        dist.pop(start)
        return {n: d for n, d in dist.items() if n in ents and not _DONE.search(ents[n][1])}

    people = {p: s - hubs for p, s in people_of.items()}
    shared = {
        proj: sorted(p for p in active - {proj} if people.get(p, set()) & people.get(proj, set())) for proj in active
    }
    projs = sorted(people)
    both = {(a, b): sorted(people[a] & people[b]) for a in projs for b in projs if a < b}
    return {"hubs": hubs, "cutoff": cutoff, "shared": shared, "both": both, "affected": affected}


def _members(result: dict[str, Any]) -> list[str]:
    return sorted(m["entity"] for m in result["members"])


def _shared(b: Any, proj: str) -> dict[str, Any]:
    steps = tuple(parse_steps(["any:person", "any:project"]))
    return b.via([Chain(proj, steps)], exclude_hubs=True, statuses=["open"])


def _both(b: Any, a: str, c: str) -> dict[str, Any]:
    step = tuple(parse_steps(["any:person"]))
    return b.via([Chain(a, step), Chain(c, step)], exclude_hubs=True)


def _blast(b: Any, start: str) -> dict[str, Any]:
    return b.via([Chain(start, tuple(parse_steps(["dependency_of,blocks+"])))], max_depth=4, statuses=["open"])


# ----- the three families against the oracle ------------------------------------------------------------


def test_every_family_matches_the_independent_computation(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    g = load_graph(vault, "owner")
    want = _oracle(g)
    assert want["hubs"] == {"Alex"} and want["cutoff"] == 4
    projects = sorted(n for n, e in g.entities.items() if e["type"] == "project")
    for proj in projects:
        if _DONE.search(str(g.entities[proj].get("status") or "")):
            continue
        assert _members(_shared(b, proj)) == want["shared"][proj], proj
        reach = want["affected"](proj)
        got = _blast(b, proj)
        assert {m["entity"]: m["hops"] for m in got["members"]} == reach, proj
    for (a, c), common in want["both"].items():
        assert _members(_both(b, a, c)) == common, (a, c)
    # The fixture exercises every family with a non-trivial answer.
    assert want["shared"]["Atlas Rollout"] == ["Beacon Pilot", "Cedar Migration", "Garnet Study"]
    assert want["both"][("Atlas Rollout", "Beacon Pilot")] == ["Priya"]
    assert want["affected"]("Harbor Upgrade") == {
        "Atlas Rollout": 1,
        "Cedar Migration": 2,
        "Wire gateway": 2,
        "Beacon Pilot": 3,
        "Ember Audit": 4,
    }


def test_shared_stakeholders_say_who_connects_them(vault: Path) -> None:
    res = _shared(FilesBackend(vault, "owner"), "Atlas Rollout")
    by = {m["entity"]: m for m in res["members"]}
    assert by["Beacon Pilot"]["via"] == ["Priya"]
    assert by["Cedar Migration"]["via"] == ["Sam"]
    assert by["Cedar Migration"]["label"]["visibility"] == "normal"
    assert by["Garnet Study"]["via"] == ["Noor"]
    ev = by["Beacon Pilot"]["evidence"][0]
    assert ev["start"] == "Atlas Rollout" and ev["hops"] == 2 and not ev["more_paths"]
    assert ev["paths"] == [[("worked_on_by", "Priya"), ("works_on", "Beacon Pilot")]]
    # Garnet's link is declared only by the projects: the walk reads the inverses.
    assert by["Garnet Study"]["evidence"][0]["paths"] == [[("owned_by", "Noor"), ("works_on", "Garnet Study")]]
    assert res["hubs"] == {
        "cutoff": 4,
        "open_projects": 7,
        "dropped": [{"entity": "Alex", "open_projects": 5, "label": res["hubs"]["dropped"][0]["label"]}],
    }
    assert res["hubs"]["dropped"][0]["label"]["path"] == "knowledge-base/people/alex.md"
    assert res["unknown_rel_types"] == []


def test_blast_radius_reports_hops_and_the_chain(vault: Path) -> None:
    res = _blast(FilesBackend(vault, "owner"), "Harbor Upgrade")
    by = {m["entity"]: m for m in res["members"]}
    assert [m["entity"] for m in res["members"]][:1] == ["Atlas Rollout"]
    assert by["Beacon Pilot"]["via"] == ["Atlas Rollout", "Wire gateway"]
    assert by["Beacon Pilot"]["evidence"][0]["paths"] == [
        [("dependency_of", "Atlas Rollout"), ("dependency_of", "Wire gateway"), ("blocks", "Beacon Pilot")]
    ]
    assert "Old cleanup" not in by and "Delta Archive" not in by  # reached, but done
    deeper = FilesBackend(vault, "owner").via(
        [Chain("Harbor Upgrade", tuple(parse_steps(["dependency_of,blocks+"])))], max_depth=5
    )
    assert {"Fjord Launch", "Old cleanup", "Delta Archive"} <= set(_members(deeper))
    assert res["hubs"] is None


def test_a_dangling_name_is_passed_through_but_never_returned(vault: Path) -> None:
    chain = [Chain("Ghost task", tuple(parse_steps(["depends_on", "dependency_of"])))]
    owner = FilesBackend(vault, "owner").via(chain)
    assert _members(owner) == ["Spec follow-up"]
    assert owner["members"][0]["via"] == ["Unwritten Spec"] and owner["labels"]["Unwritten Spec"] is None
    assert FilesBackend(vault, "owner").via([Chain("Ghost task", (parse_step("depends_on"),))])["members"] == []
    # A narrow reader's graph has no dangling names: they could be a hidden entity's.
    assert FilesBackend(vault, "elsewhere").via(chain)["members"] == []
    text = _kb(vault, "via", "Ghost task", "depends_on", "dependency_of")
    assert "      Ghost task: via Unwritten Spec" in text.stdout and "1 entity at the end" in text.stdout


# ----- hubs and filters ---------------------------------------------------------------------------------


def test_hubs_are_kept_unless_excluded_and_the_cutoff_can_be_set(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    steps = tuple(parse_steps(["any:person", "any:project"]))
    kept = b.via([Chain("Atlas Rollout", steps)], statuses=["open"])
    assert _members(kept) == ["Beacon Pilot", "Cedar Migration", "Ember Audit", "Fjord Launch", "Garnet Study"]
    assert {m["entity"]: m["via"] for m in kept["members"]}["Ember Audit"] == ["Alex"]
    # At 1, Priya (two open projects) and Sam are hubs too; Noor (two) as well.
    strict = b.via([Chain("Atlas Rollout", steps)], exclude_hubs=1, statuses=["open"])
    assert _members(strict) == []
    assert [h["entity"] for h in strict["hubs"]["dropped"]] == ["Alex", "Noor", "Priya", "Sam"]
    # A hub is never a member either: people on both Atlas and Cedar.
    both = b.via([Chain("Atlas Rollout", steps[:1]), Chain("Cedar Migration", steps[:1])])
    assert _members(both) == ["Alex", "Sam"]
    assert _members(_both(b, "Atlas Rollout", "Cedar Migration")) == ["Sam"]
    with pytest.raises(ChainError, match="0 or more"):
        b.via([Chain("Atlas Rollout", steps)], exclude_hubs=-1)


def test_status_and_type_filter_the_end_set(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    chain = [Chain("Atlas Rollout", tuple(parse_steps(["dependency_of,blocks+"])))]
    assert _members(b.via(chain)) == [
        "Beacon Pilot",
        "Cedar Migration",
        "Delta Archive",
        "Ember Audit",
        "Fjord Launch",
        "Old cleanup",
        "Wire gateway",
    ]
    assert _members(b.via(chain, types=["Task"])) == ["Old cleanup", "Wire gateway"]
    assert _members(b.via(chain, statuses=["archived", "DONE"])) == ["Delta Archive", "Old cleanup"]
    assert _members(b.via(chain, statuses=["open"], types=["task"])) == ["Wire gateway"]
    # Fjord has no status: blank counts as open.
    assert "Fjord Launch" in _members(b.via(chain, statuses=["open"]))
    # A step's :TYPE filters where that step lands, not only the end.
    typed = b.via([Chain("Atlas Rollout", tuple(parse_steps(["dependency_of:task"])))])
    assert _members(typed) == ["Old cleanup", "Wire gateway"]
    # A closure's :TYPE picks where it may stop; it still passes through other types (Wire gateway, a task).
    projects_only = b.via([Chain("Harbor Upgrade", tuple(parse_steps(["dependency_of,blocks+:project"])))])
    assert _members(projects_only) == [
        "Atlas Rollout",
        "Beacon Pilot",
        "Cedar Migration",
        "Delta Archive",
        "Ember Audit",
    ]
    assert {m["entity"]: m["via"] for m in projects_only["members"]}["Beacon Pilot"] == [
        "Atlas Rollout",
        "Wire gateway",
    ]


def test_unknown_types_are_reported_and_steps_validated(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    res = b.via([Chain("Atlas Rollout", tuple(parse_steps(["workson"])))])
    assert res["members"] == [] and res["unknown_rel_types"] == ["workson"]
    one, two = parse_step("depends_on|blocks+:Task,project"), parse_step("blocks,depends_on:project,task+")
    assert (
        (one.rels, one.closure, one.types)
        == (two.rels, two.closure, two.types)
        == (
            frozenset({"depends_on", "blocks"}),
            True,
            frozenset({"task", "project"}),
        )
    )
    assert parse_step("any").rels is None and not parse_step("any").closure
    for bad, msg in (
        ("", "empty step"),
        ("works on", "isn't a name"),
        ("any,works_on", "already matches"),
        ("works_on:", "empty entity type"),
        (",", "empty relationship type"),
    ):
        with pytest.raises(ChainError, match=msg):
            parse_step(bad)
    with pytest.raises(ChainError, match="at least one step"):
        parse_steps([])
    with pytest.raises(ChainError, match="no chain"):
        b.via([])
    with pytest.raises(ChainError, match="max-depth"):
        b.via([Chain("Atlas Rollout", (parse_step("works_on"),))], max_depth=0)


def test_status_helpers() -> None:
    assert is_open("") and is_open("In progress") and not is_open("Cancelled") and not is_open("completed")
    assert status_matches("Active", {"active"}) and status_matches("", {"open"})
    assert not status_matches("done", {"open", "active"})
    assert default_hub_cutoff(3) == 4 and default_hub_cutoff(40) == 10


def test_evidence_paths_are_capped_but_via_is_complete(tmp_path: Path) -> None:
    v = tmp_path / "vault"
    _write(v, "scout-config.yaml", "schema_version: 1\n")
    _write(v, "knowledge-base/ontology/schema.yaml", ENGINE_SCHEMA.read_text(encoding="utf-8"))
    clear_frontmatter_cache()
    _write(v, "knowledge-base/projects/a.md", _note("Alpha", "project"))
    _write(v, "knowledge-base/projects/b.md", _note("Bravo", "project"))
    for i in range(7):
        _write(
            v,
            f"knowledge-base/people/p{i}.md",
            _note(f"Person {i}", "person", [("works_on", "Alpha"), ("works_on", "Bravo")]),
        )
    res = FilesBackend(v, "owner").via([Chain("Alpha", tuple(parse_steps(["any", "any"])))])
    (bravo,) = [m for m in res["members"] if m["entity"] == "Bravo"]
    assert len(bravo["via"]) == 7
    assert len(bravo["evidence"][0]["paths"]) == 5 and bravo["evidence"][0]["more_paths"]


# ----- visibility ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("reader", ["elsewhere", "agent:person:priya@example.com"])
def test_a_narrow_reader_never_sees_a_hidden_connector(vault: Path, reader: str) -> None:
    b = FilesBackend(vault, reader)
    shared = _shared(b, "Atlas Rollout")
    both = _both(b, "Atlas Rollout", "Cedar Migration")
    for res in (shared, both):
        assert "Sam" not in json.dumps(res, default=str)
    if reader.startswith("agent:"):
        assert shared["members"] == [] and shared["hubs"]["open_projects"] == 0
        return
    assert _members(shared) == ["Beacon Pilot", "Garnet Study"]
    assert both["members"] == []


# ----- name resolution and the CLI ----------------------------------------------------------------------


def test_starts_resolve_through_the_backend(vault: Path) -> None:
    b = FilesBackend(vault, "owner")
    assert resolve_entity_name(b, "Atlas Rollout") == (
        "Atlas Rollout",
        {"input": "Atlas Rollout", "entity": "Atlas Rollout", "matched": "name"},
    )
    assert resolve_entity_name(b, "atlas")[0] == "Atlas Rollout"
    assert resolve_entity_name(b, "noor haddad") == (
        "Noor",
        {"input": "noor haddad", "entity": "Noor", "matched": "alias"},
    )
    with pytest.raises(UsageError, match="no entity matches"):
        resolve_entity_name(b, "zzz-nothing")


def test_ambiguous_names_list_the_candidates(tmp_path: Path) -> None:
    v = tmp_path / "vault"
    _write(v, "scout-config.yaml", "schema_version: 1\n")
    _write(v, "knowledge-base/ontology/schema.yaml", ENGINE_SCHEMA.read_text(encoding="utf-8"))
    clear_frontmatter_cache()
    _write(v, "knowledge-base/projects/one.md", _note("Orbit One", "project", aliases="[Orbit]"))
    _write(v, "knowledge-base/projects/two.md", _note("Orbit Two", "project", aliases="[Orbit]"))
    with pytest.raises(UsageError, match="several entities: 'Orbit One', 'Orbit Two'"):
        resolve_entity_name(FilesBackend(v, "owner"), "orbit")


def test_split_via_args() -> None:
    assert split_via_args(["A", "works_on", "--and", "B", "x", "--exclude-hubs"]) == (
        [["A", "works_on"], ["B", "x"]],
        True,
    )
    assert split_via_args(["A", "r", "--exclude-hubs=3"])[1] == 3
    assert split_via_args(["A", "r", "--exclude-hubs", "2"]) == ([["A", "r"]], 2)
    for bad, msg in (
        (["A"], "at least one step"),
        (["A", "r", "--and"], "at least one step"),
        (["A", "r", "--exclude-hubs=x"], "whole number"),
        (["A", "r", "--bogus"], "no such option"),
    ):
        with pytest.raises(UsageError, match=msg):
            split_via_args(bad)


def _kb(vault: Path, *args: str, reader: str | None = None) -> Result:
    env = {"SCOUT_READER": reader} if reader else {}
    return runner.invoke(app, ["kb", *args, "--repo", str(vault)], env=env)


def test_cli_returns_the_set_with_evidence(vault: Path) -> None:
    res = _kb(vault, "via", "atlas", "any:person", "any:project", "--status", "open", "--exclude-hubs", "--json")
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert [m["entity"] for m in data["members"]] == ["Beacon Pilot", "Cedar Migration", "Garnet Study"]
    assert data["resolved"] == [{"input": "atlas", "entity": "Atlas Rollout", "matched": "slug"}]
    assert data["members"][0]["evidence"][0]["paths"][0] == [
        {"type": "worked_on_by", "node": "Priya"},
        {"type": "works_on", "node": "Beacon Pilot"},
    ]
    assert data["hubs"]["dropped"][0]["entity"] == "Alex"

    text = _kb(vault, "via", "Atlas Rollout", "any:person", "any:project", "--status", "open", "--exclude-hubs=4")
    assert text.exit_code == 0, text.output
    assert "  [2 hops] Beacon Pilot (project, active)" in text.stdout
    assert "      Atlas Rollout: via Priya" in text.stdout
    assert "3 entities at the end of any:person any:project from 'Atlas Rollout'." in text.stdout
    assert "Left out 1 hub linked to more than 4 of 7 open projects: Alex (5)." in text.stdout

    both = _kb(vault, "via", "Atlas Rollout", "any:person", "--and", "Beacon Pilot", "any:person")
    assert both.exit_code == 0, both.output
    assert "Atlas Rollout: works_on" not in both.stdout  # the edge out of Atlas is the inverse
    assert "      Atlas Rollout: worked_on_by" in both.stdout and "      Beacon Pilot: worked_on_by" in both.stdout
    assert "2 entities at the end of" in both.stdout

    blast = _kb(vault, "via", "Harbor Upgrade", "dependency_of,blocks+", "--max-depth", "4", "--type", "task")
    assert "[2 hops] Wire gateway (task, open)" in blast.stdout
    assert "Harbor Upgrade: via Atlas Rollout" in blast.stdout

    none = _kb(vault, "via", "Atlas Rollout", "workson", "--exclude-hubs")
    assert "0 entities" in none.stdout and "No relationship in this vault has the type workson" in none.stdout
    assert "No hub (more than 4 open projects) was in the way." in none.stdout


def test_cli_refuses_what_it_cannot_run(vault: Path) -> None:
    assert _kb(vault, "via", "Atlas Rollout").exit_code == 2
    assert _kb(vault, "via", "Atlas Rollout", "works on").exit_code == 2
    assert _kb(vault, "via", "nothing-like-it", "works_on").exit_code == 2
    assert _kb(vault, "via", "Atlas Rollout", "works_on", "--max-depth", "0").exit_code == 2
    assert _kb(vault, "via", "Atlas Rollout", "works_on", "--exlude-hubs").exit_code == 2


def test_cli_help_tells_an_agent_when_to_use_it(vault: Path) -> None:
    listing = runner.invoke(app, ["kb", "--help"], env={"COLUMNS": "200"}).stdout
    assert re.search(r"via\s+Shared people, people on both, blast radius\.", listing)
    page = runner.invoke(app, ["kb", "via", "--help"], env={"COLUMNS": "200"}).stdout
    for needle in (
        "Exact sets",
        "share a person",
        "worked on both",
        "slip",
        "--exclude-hubs",
        "--and",
        "dependency_of,blocks+",
    ):
        assert needle in page, needle


def test_delegates_may_run_it_and_the_read_gate_knows_it(vault: Path) -> None:
    assert delegate_write_refusal(["kb", "via"], {"SCOUT_READER": "delegate:phone"}) is None
    res = _kb(vault, "via", "Atlas Rollout", "any:person", "--json", "--reader", "elsewhere")
    assert res.exit_code == 0, res.output
    assert [m["entity"] for m in json.loads(res.stdout)["members"]] == ["Alex", "Noor", "Priya"]  # not Sam
    assert raw_kb_read('cat $(scoutctl kb via "Atlas Rollout" works_on)')
