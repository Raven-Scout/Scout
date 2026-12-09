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
    status_text,
)
from scout.kb.ontology import KnowledgeGraph, clear_frontmatter_cache
from scout.kb.raw_read import raw_kb_read
from scout.kb.read import UsageError, load_graph, split_via_args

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


def _bare_vault(vault: Path) -> Path:
    clear_frontmatter_cache()
    _write(vault, "scout-config.yaml", "schema_version: 1\n")
    _write(vault, "knowledge-base/ontology/schema.yaml", ENGINE_SCHEMA.read_text(encoding="utf-8"))
    return vault


def build_status_vault(vault: Path) -> Path:
    """Statuses YAML reads as a list, a map or null (blank in both backends), and Rin, who links to all of
    them and so is a hub at any cutoff under 3: the three blank statuses count as open, Done Status doesn't."""
    _bare_vault(vault)
    for slug, name, status in (
        ("list", "List Status", "[active, paused]"),
        ("null", "Null Status", "null"),
        ("map", "Map Status", "{phase: one}"),
        ("done", "Done Status", "done"),
    ):
        _write(vault, f"knowledge-base/projects/{slug}/{slug}.md", _note(name, "project", status=status))
    rin = [("works_on", p) for p in ("List Status", "Null Status", "Map Status", "Done Status")]
    _write(vault, "knowledge-base/people/rin.md", _note("Rin", "person", rin))
    _write(vault, "knowledge-base/people/tao.md", _note("Tao", "person", [("works_on", "List Status")]))
    return vault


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
        ("-1", "not starting with -"),
    ):
        with pytest.raises(ChainError, match=msg):
            parse_step(bad)
    with pytest.raises(ChainError, match="at least one step"):
        parse_steps([])
    with pytest.raises(ChainError, match="no chain"):
        b.via([])
    with pytest.raises(ChainError, match="max-depth"):
        b.via([Chain("Atlas Rollout", (parse_step("works_on"),))], max_depth=0)


def test_status_text_blanks_what_is_not_one_status() -> None:
    for blank in (None, ["a", "b"], {"a": 1}, "", "null", "Null", "~", "[a, b]", "{a: b}"):
        assert status_text(blank) == "", blank
    assert status_text(" Active ") == "Active" and status_text(True) == "True" and status_text(3) == "3"


def test_a_list_or_null_status_is_blank_and_counts_as_open(tmp_path: Path) -> None:
    v = build_status_vault(tmp_path / "vault")
    b = FilesBackend(v, "owner")
    res = b.via([Chain("Rin", tuple(parse_steps(["any:project"])))])
    assert {m["entity"]: m["status"] for m in res["members"]} == {
        "Done Status": "done",
        "List Status": "",
        "Map Status": "",
        "Null Status": "",
    }
    hub = b.via([Chain("Tao", tuple(parse_steps(["any:project", "any:person"])))], exclude_hubs=2)
    assert hub["hubs"]["open_projects"] == 3 and hub["hubs"]["dropped"][0]["entity"] == "Rin"
    assert hub["members"] == []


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


def test_a_shortest_path_is_always_among_the_evidence(tmp_path: Path) -> None:
    """Five 3-hop paths sort before the 2-hop one by name; the 2-hop one must still be shown, first."""
    v = _bare_vault(tmp_path / "vault")
    start = [("dependency_of", "Middle"), ("dependency_of", "Zulu")]
    _write(v, "knowledge-base/projects/start.md", _note("Start", "project", start))
    mid = [("dependency_of", f"Node {i}") for i in range(1, 6)]
    _write(v, "knowledge-base/projects/middle.md", _note("Middle", "project", mid))
    _write(v, "knowledge-base/projects/target.md", _note("Target", "project"))
    for i in range(1, 6):
        _write(v, f"knowledge-base/projects/n{i}.md", _note(f"Node {i}", "project", [("about", "Target")]))
    _write(v, "knowledge-base/projects/zulu.md", _note("Zulu", "project", [("about", "Target")]))
    res = FilesBackend(v, "owner").via([Chain("Start", tuple(parse_steps(["dependency_of+", "about"])))])
    (target,) = [m for m in res["members"] if m["entity"] == "Target"]
    ev = target["evidence"][0]
    assert target["hops"] == ev["hops"] == 2
    assert ev["paths"][0] == [("dependency_of", "Zulu"), ("about", "Target")]
    assert [len(p) for p in ev["paths"]] == [2, 3, 3, 3, 3] and ev["more_paths"]


def test_every_relationship_between_one_pair_is_evidence(tmp_path: Path) -> None:
    v = _bare_vault(tmp_path / "vault")
    _write(v, "knowledge-base/projects/alpha.md", _note("Alpha", "project"))
    _write(v, "knowledge-base/people/kim.md", _note("Kim", "person", [("works_on", "Alpha"), ("owner_of", "Alpha")]))
    res = FilesBackend(v, "owner").via([Chain("Alpha", tuple(parse_steps(["any:person"])))])
    assert res["members"][0]["evidence"][0]["paths"] == [[("owned_by", "Kim")], [("worked_on_by", "Kim")]]
    text = _kb(v, "via", "Alpha", "any:person")
    assert "      Alpha: owned_by, worked_on_by" in text.stdout


def test_with_and_a_member_is_as_far_as_its_longest_chain(tmp_path: Path) -> None:
    """Zed is 1 hop from both starts, Ana 1 from Alpha but 2 from Bravo: Ana's hops are 2, so Zed comes first."""
    v = _bare_vault(tmp_path / "vault")
    _write(v, "knowledge-base/projects/alpha.md", _note("Alpha", "project"))
    _write(v, "knowledge-base/projects/bravo.md", _note("Bravo", "project", [("depends_on", "Charlie")]))
    _write(v, "knowledge-base/projects/charlie.md", _note("Charlie", "project"))
    _write(v, "knowledge-base/people/zed.md", _note("Zed", "person", [("works_on", "Alpha"), ("works_on", "Bravo")]))
    _write(v, "knowledge-base/people/ana.md", _note("Ana", "person", [("works_on", "Alpha"), ("works_on", "Charlie")]))
    res = FilesBackend(v, "owner").via(
        [Chain("Alpha", tuple(parse_steps(["any"]))), Chain("Bravo", tuple(parse_steps(["any+"])))], max_depth=2
    )
    assert [(m["entity"], m["hops"], [e["hops"] for e in m["evidence"]]) for m in res["members"]] == [
        ("Zed", 1, [1, 1]),
        ("Ana", 2, [1, 2]),
    ]


def test_output_is_bounded_and_says_so(tmp_path: Path) -> None:
    v = _bare_vault(tmp_path / "vault")
    _write(v, "knowledge-base/projects/alpha.md", _note("Alpha", "project"))
    _write(v, "knowledge-base/projects/bravo.md", _note("Bravo", "project"))
    for i in range(30):
        rels = [("works_on", "Alpha"), ("works_on", "Bravo")]
        _write(v, f"knowledge-base/people/p{i:02}.md", _note(f"Person {i:02}", "person", rels))
    b = FilesBackend(v, "owner")
    people = b.via([Chain("Alpha", tuple(parse_steps(["any"])))], limit=10)
    assert len(people["members"]) == 10 and people["total"] == 30 and people["truncated"]
    everyone = b.via([Chain("Alpha", tuple(parse_steps(["any"])))], limit=0)
    assert len(everyone["members"]) == 30 and not everyone["truncated"]
    with pytest.raises(ChainError, match="--limit"):
        b.via([Chain("Alpha", tuple(parse_steps(["any"])))], limit=-1)
    (bravo,) = b.via([Chain("Alpha", tuple(parse_steps(["any", "any"])))])["members"]
    assert len(bravo["via"]) == 20 and bravo["via_total"] == 30
    assert len(bravo["evidence"][0]["via"]) == 20 and bravo["evidence"][0]["via_total"] == 30

    text = _kb(v, "via", "Alpha", "any", "any")
    assert (
        "      Alpha: via Person 00, Person 01, Person 02, Person 03, Person 04, Person 05 and 24 more" in text.stdout
    )
    cut = _kb(v, "via", "Alpha", "any", "--limit", "5")
    assert "30 entities at the end of any from 'Alpha'." in cut.stdout
    assert "Showing the first 5 (fewest hops first); --limit N shows more, --limit 0 all." in cut.stdout
    assert cut.stdout.count("[1 hop]") == 5
    data = json.loads(_kb(v, "via", "Alpha", "any", "--json").stdout)
    assert len(data["members"]) == 30 and data["total"] == 30 and not data["truncated"]  # default limit 50
    assert "Showing the first" not in _kb(v, "via", "Alpha", "any").stdout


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


def test_starts_resolve_like_every_graph_verb(vault: Path) -> None:
    """Starts go through ``backend.resolve_entity`` (#968): the same "resolved" line and errors as kb neighbors."""
    exact = _kb(vault, "via", "Atlas Rollout", "any:person")
    assert exact.exit_code == 0 and exact.stderr == "" and not exact.stdout.startswith("resolved")
    slug = _kb(vault, "via", "atlas", "any:person")
    assert slug.stdout.splitlines()[0] == 'resolved "atlas" → Atlas Rollout'
    alias = _kb(vault, "via", "noor haddad", "any:project", "--json")
    assert alias.stderr.strip() == 'resolved "noor haddad" → Noor'
    data = json.loads(alias.stdout)
    assert data["starts"] == ["Noor"] and data["resolved"][0]["name"] == "Noor"
    assert data["resolved"][0]["status"] == "resolved"
    assert [m["entity"] for m in data["members"]] == ["Atlas Rollout", "Garnet Study"]
    both = _kb(vault, "via", "atlas", "any:person", "--and", "projects/beacon/beacon.md", "any:person", "--json")
    assert both.stderr.splitlines() == [
        'resolved "atlas" → Atlas Rollout',
        'resolved "projects/beacon/beacon.md" → Beacon Pilot',
    ]
    # Not an entity: walked as typed, like kb neighbors, so a full reader can start from a dangling name.
    ghost = _kb(vault, "via", "Unwritten Spec", "dependency_of", "--json")
    assert ghost.exit_code == 0
    assert [m["entity"] for m in json.loads(ghost.stdout)["members"]] == ["Ghost task", "Spec follow-up"]
    nothing = _kb(vault, "via", "zzz-nothing", "works_on")
    assert nothing.exit_code == 0 and "0 entities" in nothing.stdout


def test_an_ambiguous_start_is_a_usage_error(tmp_path: Path) -> None:
    v = _bare_vault(tmp_path / "vault")
    _write(v, "knowledge-base/projects/one.md", _note("Orbit One", "project", aliases="[Orbit]"))
    _write(v, "knowledge-base/projects/two.md", _note("Orbit Two", "project", aliases="[Orbit]"))
    amb = _kb(v, "via", "orbit", "any")
    assert amb.exit_code == 2 and amb.stdout == ""
    assert '"orbit" matches 2 entities: Orbit One, Orbit Two' in amb.stderr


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
        (["A", "r", "-status", "open"], "no such option: -status"),
        (["A", "r", "--exclude-hubs", "-1"], "no such option: -1"),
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
    assert [r["name"] for r in data["resolved"]] == ["Atlas Rollout"]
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
    assert _kb(vault, "via", "Atlas Rollout", "works_on", "--max-depth", "0").exit_code == 2
    assert _kb(vault, "via", "Atlas Rollout", "works_on", "--exlude-hubs").exit_code == 2
    assert _kb(vault, "via", "Atlas Rollout", "works_on", "--exclude-hubs", "-1").exit_code == 2
    assert _kb(vault, "via", "Atlas Rollout", "works_on", "-status", "open").exit_code == 2
    assert _kb(vault, "via", "Atlas Rollout", "works_on", "--limit", "-1").exit_code == 2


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
