"""The KB sections of session-context.json: project knowledge, people context, size budget."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from scout.kb.ontology import clear_frontmatter_cache
from scout.scripts import session_context_kb as kbs

DAY = dt.date(2026, 4, 15)
PROJECTS = "knowledge-base/projects"


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


FRONT = """---
name: widgets
type: project
status: "Active"
priority: "🔴"
as_of: 2026-04-10
---
# Widgets

## Where it stands
- Release slipped a week. [[widgets-release]]

## Go deeper
- **Release**: [[widgets-release]], how the release train works.
- **Decisions**: [[widgets-decisions]], the full record.

## History
Started in 2025.
"""


def _note(as_of: str | None) -> str:
    head = f"as_of: {as_of}\n" if as_of else ""
    return f"---\ndomain: widgets\n{head}---\n# Note\n"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    root = tmp_path / "vault"
    _write(root, "scout-config.yaml", "schema_version: 1\nuser:\n  name: Sam Rivera\n")
    _write(root, f"{PROJECTS}/widgets/widgets.md", FRONT)
    _write(root, f"{PROJECTS}/widgets/knowledge/widgets-release.md", _note("2026-04-12"))
    _write(root, f"{PROJECTS}/widgets/knowledge/widgets-decisions.md", _note("2026-03-01"))
    _write(root, f"{PROJECTS}/widgets/knowledge/widgets-notes.md", _note(None))
    _write(root, f"{PROJECTS}/legacy/legacy.md", "---\nname: legacy\ntype: project\nstatus: Done\npriority: low\n---\n")
    _write(root, f"{PROJECTS}/legacy/knowledge/legacy-why.md", _note("2025-01-01"))
    _write(
        root, f"{PROJECTS}/gateway/gateway.md", "---\nname: gateway\ntype: project\nstatus: active\n---\n# Gateway\n"
    )
    return root


def _labels(vault: Path, private: tuple[str, ...] = ()) -> dict[str, str]:
    return {
        p.relative_to(vault).as_posix(): ("private" if p.relative_to(vault).as_posix() in private else "normal")
        for p in (vault / "knowledge-base").rglob("*.md")
    }


# ----- project knowledge -----------------------------------------------------------


def test_each_active_project_lists_its_go_deeper_map_and_notes(vault: Path) -> None:
    section = kbs.project_knowledge(vault, _labels(vault), full=True)
    assert section["total"] == 2 and section["truncated"] is False
    rows = {r["project"]: r for r in section["projects"]}
    assert set(rows) == {"widgets", "gateway"}  # status Done is not active
    widgets = rows["widgets"]
    assert widgets["path"] == f"{PROJECTS}/widgets/widgets.md" and widgets["as_of"] == "2026-04-10"
    assert widgets["go_deeper"] == [
        "- **Release**: [[widgets-release]], how the release train works.",
        "- **Decisions**: [[widgets-decisions]], the full record.",
    ]
    assert [(n["path"].rsplit("/", 1)[1], n["as_of"]) for n in widgets["knowledge"]] == [
        ("widgets-release.md", "2026-04-12"),
        ("widgets-decisions.md", "2026-03-01"),
        ("widgets-notes.md", None),
    ]
    assert widgets["knowledge_total"] == 3
    assert rows["gateway"]["knowledge"] == [] and rows["gateway"]["go_deeper"] == []


def test_labels_carry_through_and_a_delegate_sees_only_its_paths(vault: Path) -> None:
    private = f"{PROJECTS}/widgets/knowledge/widgets-decisions.md"
    rows = kbs.project_knowledge(vault, _labels(vault, (private,)), full=True)["projects"]
    notes = {n["path"]: n["visibility"] for r in rows for n in r["knowledge"]}
    assert notes[private] == "private"
    unlabelled = kbs.project_knowledge(vault, {}, full=True)["projects"]
    assert {n["visibility"] for r in unlabelled for n in r["knowledge"]} == {"private"}  # fail closed
    shown = {f"{PROJECTS}/widgets/widgets.md": "normal", f"{PROJECTS}/widgets/knowledge/widgets-release.md": "normal"}
    delegate = kbs.project_knowledge(vault, shown, full=False)["projects"]
    assert [r["project"] for r in delegate] == ["widgets"]
    assert [n["path"] for n in delegate[0]["knowledge"]] == [f"{PROJECTS}/widgets/knowledge/widgets-release.md"]


@pytest.mark.parametrize(
    ("status", "active"),
    [("Active", True), ("🟡 at risk", True), ("⚪ paused", False), ("Archived", False), ("on hold", False), ("", True)],
)
def test_is_active_project(status: str, active: bool) -> None:
    assert kbs.is_active_project({"status": status}) is active


def test_long_maps_are_capped(vault: Path) -> None:
    for i in range(kbs.KNOWLEDGE_MAX_NOTES + 5):
        _write(vault, f"{PROJECTS}/gateway/knowledge/n{i:02}.md", _note("2026-01-01"))
    rows = kbs.project_knowledge(vault, _labels(vault), full=True)["projects"]
    gateway = next(r for r in rows if r["project"] == "gateway")
    assert len(gateway["knowledge"]) == kbs.KNOWLEDGE_MAX_NOTES
    assert gateway["knowledge_total"] == kbs.KNOWLEDGE_MAX_NOTES + 5


# ----- people ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("frontmatter", "head", "state"),
    [
        ({"status": "on paternity leave"}, "", "leave"),
        ({"status": "OOF"}, "", "leave"),
        ({"status": "back from vacation"}, "", None),
        ({"status": "active"}, "", None),
        ({"status": "departed"}, "", "departed"),
        ({"oof": {"from": "2026-04-10", "until": "2026-04-20"}}, "", "leave"),
        ({"oof": {"from": "2026-04-16", "until": "2026-04-20"}}, "", None),  # starts tomorrow
        ({"oof": {"from": "2026-04-01", "until": "2026-04-14"}}, "", None),  # ended yesterday
        ({"oof": {"from_approx": "2026-04-01", "status": "ended"}}, "", None),
        ({"leave": {"from": "2026-04-01"}}, "", "leave"),  # open-ended
        ({}, "---\nname: x\n---\n### 🚨 ACTIVE STATUS\nOut until further notice.\n", "active_status_block"),
        ({}, "---\nname: x\n---\n# Alex\nNothing special.\n", None),
        ({"status": "back from leave"}, "---\nname: x\n---\n### 🚨 ACTIVE STATUS\nOld block.\n", None),
        ({"status": "Active (formerly the platform lead)"}, "", None),  # "former" is no longer departed
        ({"status": "left in March"}, "", "active_status_block"),  # left what? read the note
        ({"status": "offboarded"}, "", "departed"),
        ({"ooo": {"until": "2026-04-30"}}, "", "leave"),
        ({"out_of_office": {"note": "parental leave, no dates yet"}}, "", "active_status_block"),  # undated
        ({"leave": {"type": "parental"}}, "", "active_status_block"),
        ({"leave": {}}, "", "active_status_block"),
        ({"on_leave": True}, "", "leave"),
        ({"oof": "see body"}, "", None),  # not a mapping
        ({"oof": {"from": "not a date"}}, "", "active_status_block"),  # undated in effect
        ({}, "---\nname: x\n---\n## 🚨 Out sick this week\n", "active_status_block"),  # 🚨 alone
        ({}, "---\nname: x\n---\n" + "filler\n" * 200 + "### ACTIVE STATUS\n", "active_status_block"),  # deep
    ],
)
def test_leave_state(frontmatter: dict, head: str, state: str | None) -> None:
    found = kbs.leave_state(frontmatter, head, DAY)
    assert (found or {}).get("state") == state


def test_dates_may_be_dates_or_datetimes() -> None:
    import datetime as _dt

    block = {"oof": {"from": _dt.datetime(2026, 4, 10, 9, 0), "until": _dt.date(2026, 4, 20)}}
    assert kbs.leave_state(block, "", DAY) == {
        "state": "leave",
        "since": "2026-04-10",
        "until": "2026-04-20",
        "source": "oof",
    }


def test_a_dated_block_reports_its_dates() -> None:
    found = kbs.leave_state({"oof": {"from": "2026-04-10", "until": "2026-04-20"}}, "", DAY)
    assert found == {"state": "leave", "since": "2026-04-10", "until": "2026-04-20", "source": "oof"}


def _person(vault: Path, slug: str, name: str, extra: str = "", rels: str = "", body: str = "") -> None:
    relationships = f"relationships:\n{rels}" if rels else ""
    _write(
        vault, f"knowledge-base/people/{slug}.md", f"---\nname: {name}\ntype: person\n{extra}{relationships}---\n{body}"
    )


@pytest.fixture
def people_vault(vault: Path) -> Path:
    _person(
        vault,
        "sam-rivera",
        "Sam Rivera",
        "email: sam@example.com\n",
        '  - type: reports_to\n    target: "[[Priya Shah]]"\n',
    )
    _person(vault, "priya-shah", "Priya Shah", "role: Director\nteam: Platform\n")
    _person(
        vault,
        "alex-chen",
        "Alex Chen",
        "role: Engineer\nstatus: on leave\n",
        '  - type: managed_by\n    target: "[[priya-shah]]"\n',
    )
    _person(vault, "jo-park", "Jo Park", "role: Designer\n", body="### 🚨 ACTIVE STATUS\nOut this week.\n")
    _person(vault, "archive/old-hand", "Old Hand", "status: on leave\n")
    return vault


def _graph(vault: Path):
    from scout.kb.read import load_graph

    return load_graph(vault, "owner")


def test_people_context_lists_leave_relations_and_the_owners_managers(people_vault: Path) -> None:
    items = "- [ ] [#WIDG] Ask [[people/alex-chen|Alex]] about the release\n- 🟢 Waiting on Jo Park for mocks\n"
    ctx = kbs.people_context(_graph(people_vault), DAY, items_text=items, owner_keys=["Sam Rivera"])
    on_leave = {r["name"]: r["state"] for r in ctx["on_leave"]}
    assert on_leave == {"Alex Chen": "leave", "Jo Park": "active_status_block"}  # archive/ is left out
    relevant = {r["name"]: r for r in ctx["relevant"]}
    assert set(relevant) == {"Alex Chen", "Jo Park"}
    priya = {"name": "Priya Shah", "path": "knowledge-base/people/priya-shah.md", "visibility": "normal"}
    assert relevant["Alex Chen"]["managers"] == [priya] and relevant["Alex Chen"]["leave"] == "leave"
    assert relevant["Jo Park"]["managers"] == [] and relevant["Jo Park"]["reports"] == []
    assert relevant["Alex Chen"]["role"] == "Engineer" and relevant["Alex Chen"]["path"].endswith("alex-chen.md")
    assert relevant["Jo Park"]["leave"] == "active_status_block"
    assert [m["name"] for m in ctx["owner_managers"]] == ["Priya Shah"]
    assert ctx["relevant_total"] == 2


def test_the_owner_is_found_by_email_too(people_vault: Path) -> None:
    ctx = kbs.people_context(_graph(people_vault), DAY, owner_keys=["", "sam@example.com"])
    assert [m["name"] for m in ctx["owner_managers"]] == ["Priya Shah"]
    assert ctx["relevant"] == []


def test_people_context_without_a_graph_is_empty() -> None:
    assert kbs.people_context(None, DAY) == {"on_leave": [], "relevant": [], "relevant_total": 0, "owner_managers": []}


def test_mentioned_people_needs_a_link_or_the_full_name() -> None:
    people = {
        "Alex Chen": {"_label": {"path": "knowledge-base/people/alex-chen.md"}, "aliases": ["AC"]},
        "Priya Shah": {"_label": {"path": "knowledge-base/people/priya-shah.md"}},
    }
    assert kbs.mentioned_people("Alex said hi; Priya too", people) == []
    assert kbs.mentioned_people("[[alex-chen]] and Priya Shah", people) == ["Alex Chen", "Priya Shah"]
    assert kbs.mentioned_people("[[AC]]", people) == ["Alex Chen"]


def test_items_text_falls_back_to_the_newest_earlier_daily_file(tmp_path: Path) -> None:
    _write(tmp_path, "action-items/action-items-2026-04-13.md", "older")
    _write(tmp_path, "action-items/action-items-2026-04-14.md", "yesterday")
    _write(tmp_path, "action-items/action-items-2026-04-16.md", "tomorrow")
    assert kbs.items_text_for(tmp_path, DAY) == "yesterday"
    _write(tmp_path, "action-items/action-items-2026-04-15.md", "today")
    assert kbs.items_text_for(tmp_path, DAY) == "today"
    assert kbs.items_text_for(tmp_path / "none", DAY) == ""


# ----- the retired research queue ----------------------------------------------------


def _entry(vault: Path, slug: str, front: str) -> None:
    _write(vault, f"knowledge-base/research-queue/{slug}.md", f"---\n{front}---\n# Brief\n")


# ----- budget ------------------------------------------------------------------------


def _size(value: object) -> int:
    return len(json.dumps(value, indent=2, default=str).encode("utf-8"))


def _big_sections() -> dict:
    note = {
        "path": "knowledge-base/projects/p/knowledge/" + "n" * 60 + ".md",
        "as_of": "2026-01-01",
        "visibility": "normal",
    }
    projects = [
        {
            "project": f"p{i}",
            "path": "x",
            "visibility": "normal",
            "as_of": None,
            "go_deeper": ["- " + "g" * 190] * 25,
            "go_deeper_total": 25,
            "knowledge": [note] * 40,
            "knowledge_total": 40,
        }
        for i in range(30)
    ]
    people = {
        "on_leave": [{"name": "n" * 30, "path": "p" * 60, "state": "leave"}] * 300,
        "relevant": [{"name": "r" * 40}] * 400,
        "relevant_total": 400,
        "owner_managers": [],
    }
    section = {"projects": projects, "total": len(projects), "truncated": False}
    return {"project_knowledge": section, "people_context": people}


def test_each_section_is_kept_within_its_budget() -> None:
    data = {"generated_at": "x", "kb_file_dates": {"a.md": {"last_updated": "y"}}, **_big_sections()}
    out = kbs.fit_budget(data)
    assert _size(out["project_knowledge"]) <= kbs.PROJECT_KNOWLEDGE_MAX_BYTES
    assert _size(out["people_context"]) <= kbs.PEOPLE_CONTEXT_MAX_BYTES
    projects = out["project_knowledge"]
    assert projects["truncated"] and projects["total"] == 30 and projects["projects"]
    assert all(r.get("truncated") and r["knowledge"] for r in projects["projects"])
    assert out["people_context"]["truncated"]
    assert out["kb_file_dates"] == data["kb_file_dates"]
    assert _size(out) <= kbs.SESSION_CONTEXT_MAX_BYTES


def test_a_large_file_shrinks_only_the_new_sections() -> None:
    dates = {f"knowledge-base/n{i:05}.md": {"last_updated": "2026-01-01", "visibility": "normal"} for i in range(2600)}
    data = {"kb_file_dates": dates, **_big_sections()}
    assert _size(dates) < kbs.SESSION_CONTEXT_MAX_BYTES < _size(kbs.fit_budget({**_big_sections()})) + _size(dates)
    out = kbs.fit_budget(data)
    assert out["kb_file_dates"] == dates
    assert _size(out) <= kbs.SESSION_CONTEXT_MAX_BYTES


def test_a_small_context_is_unchanged() -> None:
    data = {
        "project_knowledge": {"projects": [{"project": "p", "go_deeper": ["- a"], "knowledge": []}], "total": 1},
        "people_context": {},
    }
    assert kbs.fit_budget(data) == data


# ----- gather ------------------------------------------------------------------------


def test_gather_and_write_carry_the_sections_near_the_top(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.scripts import pre_session_data as psd

    monkeypatch.setattr(psd, "get_pr_authored", lambda: [])
    monkeypatch.setattr(psd, "get_pr_review_requested", lambda: [])
    ctx = psd.gather("research", scout_dir=vault, now=dt.datetime(2026, 4, 15, 9, 0, tzinfo=dt.UTC))
    assert {r["project"] for r in ctx.project_knowledge["projects"]} == {"widgets", "gateway"}
    assert set(ctx.people_context) >= {"on_leave", "relevant", "owner_managers"}
    out = tmp_path / "session-context.json"
    psd.write_context(ctx, out)
    keys = list(json.loads(out.read_text()))
    assert keys.index("project_knowledge") < keys.index("kb_file_dates")
    assert keys.index("people_context") < keys.index("git_recent")


def test_session_context_has_no_research_queue(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import pre_session_data as psd

    _entry(vault, "2026-04-02-b", "title: Urgent one\nstatus: open\npriority: urgent\n")
    monkeypatch.setattr(psd, "get_pr_authored", lambda: [])
    monkeypatch.setattr(psd, "get_pr_review_requested", lambda: [])
    ctx = psd.gather("research", scout_dir=vault, now=dt.datetime(2026, 4, 15, 9, 0, tzinfo=dt.UTC))
    out = tmp_path / "session-context.json"
    psd.write_context(ctx, out)
    assert "research_queue" not in json.loads(out.read_text())
    assert not hasattr(kbs, "research_queue")


def test_a_reader_that_sees_nothing_gets_no_kb_sections(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import pre_session_data as psd

    monkeypatch.setenv("SCOUT_READER", "agent:person:priya@example.com")
    ctx = psd.gather("research", scout_dir=vault)
    assert ctx.project_knowledge == {} and ctx.people_context == {}


def test_a_section_that_fails_is_empty(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import pre_session_data as psd

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(kbs, "project_knowledge", broken)
    projects, people = psd.get_kb_sections(vault, "owner", {}, None, DAY)
    assert projects == {} and people["on_leave"] == []


# ----- review follow-ups: parsing, anchoring, delegates, trimming ----------------------


def test_a_long_frontmatter_block_is_read_whole(vault: Path) -> None:
    filler = "".join(f"k{i}: v\n" for i in range(120))
    note = vault / f"{PROJECTS}/widgets/knowledge/widgets-long.md"
    note.write_text(f"---\n{filler}as_of: 2026-04-14\n---\n# Long\n", encoding="utf-8")
    widgets = kbs.project_knowledge(vault, _labels(vault), full=True)["projects"][1]
    assert widgets["project"] == "widgets" and widgets["knowledge"][0]["as_of"] == "2026-04-14"


def test_read_frontmatter_edges(tmp_path: Path) -> None:
    _write(tmp_path, "plain.md", "# no frontmatter\n")
    _write(tmp_path, "open.md", "---\nname: x\n")
    _write(tmp_path, "list.md", "---\n- a\n- b\n---\n")
    assert kbs.read_frontmatter(tmp_path / "plain.md") == {}
    assert kbs.read_frontmatter(tmp_path / "open.md") == {}
    assert kbs.read_frontmatter(tmp_path / "list.md") == {}
    assert kbs.read_frontmatter(tmp_path / "missing.md") == {}
    assert kbs.read_note(tmp_path / "missing.md") == ""


@pytest.mark.parametrize(
    ("front", "active"),
    [
        ({"status": "🟡 Active — phase 1 done"}, True),
        ({"status": "Active (closed beta)"}, True),
        ({"status": "🟡 Done"}, False),
        ({"status": "Active", "priority": "⚪"}, False),
    ],
)
def test_only_a_leading_word_makes_a_project_inactive(front: dict, active: bool) -> None:
    assert kbs.is_active_project(front) is active


def test_project_knowledge_falls_back_without_a_usable_config(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import scout.kb.structure

    def broken(*_: object) -> None:
        raise RuntimeError("bad config")

    monkeypatch.setattr(scout.kb.structure, "load_structure_config", broken)
    assert kbs.project_knowledge(vault, _labels(vault), full=True)["total"] == 2
    empty = {"projects": [], "total": 0, "truncated": False}
    assert kbs.project_knowledge(vault / "nowhere", {}, full=True) == empty


def test_skipped_projects_are_left_out(vault: Path) -> None:
    config = "schema_version: 1\nkb_structure:\n  skip_projects: [gateway]\n"
    (vault / "scout-config.yaml").write_text(config, encoding="utf-8")
    rows = kbs.project_knowledge(vault, _labels(vault), full=True)["projects"]
    assert [r["project"] for r in rows] == ["widgets"]


def test_a_name_two_people_share_matches_neither() -> None:
    people = {
        "Alex Chen": {"_label": {"path": "knowledge-base/people/alex-chen.md"}, "aliases": ["AC"]},
        "Ana Cruz": {"_label": {"path": "knowledge-base/people/ana-cruz.md"}, "aliases": ["AC"]},
    }
    assert kbs.mentioned_people("[[AC]]", people) == []
    assert kbs.mentioned_people("[[ana-cruz]]", people) == ["Ana Cruz"]


def test_a_dangling_manager_is_left_out(people_vault: Path) -> None:
    _person(people_vault, "kim-lee", "Kim Lee", rels='  - type: managed_by\n    target: "[[Nobody Here]]"\n')
    ctx = kbs.people_context(_graph(people_vault), DAY, items_text="[[kim-lee]]")
    assert ctx["relevant"][0]["managers"] == []


def test_a_delegate_sees_only_the_people_it_may(people_vault: Path) -> None:
    from scout.kb.read import load_graph

    config = "schema_version: 1\nprivacy:\n  delegates:\n    helper: {}\n"
    (people_vault / "scout-config.yaml").write_text(config, encoding="utf-8")
    _person(people_vault, "pat-gray", "Pat Gray", "status: on leave\nvisibility: private\n")
    owner_view = kbs.people_context(_graph(people_vault), DAY)
    assert "Pat Gray" in {r["name"] for r in owner_view["on_leave"]}
    clear_frontmatter_cache()
    delegate_view = kbs.people_context(load_graph(people_vault, "delegate:helper"), DAY)
    assert "Pat Gray" not in json.dumps(delegate_view)
    assert "Alex Chen" in {r["name"] for r in delegate_view["on_leave"]}


def test_a_graph_that_cannot_be_walked_gives_an_empty_context() -> None:
    class Broken:
        @property
        def entities(self) -> dict:
            raise RuntimeError("boom")

    assert kbs.people_context(Broken(), DAY)["on_leave"] == []


def test_relations_survive_a_failing_graph() -> None:
    class Broken:
        def related(self, _: str) -> list:
            raise RuntimeError("boom")

    assert kbs._relations(Broken(), "x", ("manages",)) == []


def test_projects_are_dropped_only_after_every_row_is_at_its_floor() -> None:
    section = _big_sections()["project_knowledge"]
    out = kbs._trim_projects(section, 4_000)
    assert out["truncated"] is True and out["total"] == 30
    assert 0 < len(out["projects"]) < 30
    assert all(len(r["knowledge"]) == 1 and r["go_deeper"] == [] for r in out["projects"])
    assert _size(out) <= 4_000
    assert kbs._trim_projects(section, 10)["projects"] == []


def test_write_context_keeps_the_file_in_budget(tmp_path: Path) -> None:
    """Guards the budget across a refactor of write_context (an atomic writer must still call fit_budget)."""
    from scout.scripts import pre_session_data as psd

    big = _big_sections()
    ctx = psd.SessionContext(
        generated_at="2026-04-15T09:00:00",
        session_type="briefing",
        project_knowledge=big["project_knowledge"],
        people_context=big["people_context"],
    )
    out = tmp_path / "session-context.json"
    psd.write_context(ctx, out)
    written = json.loads(out.read_text(encoding="utf-8"))
    # The maps are files of their own by then, so only what is still in the file is cut.
    assert written["project_knowledge"]["truncated"] is False
    assert written["people_context"]["truncated"] is True
    assert out.stat().st_size <= kbs.SESSION_CONTEXT_MAX_BYTES


def test_owner_keys_without_a_readable_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import pre_session_data as psd

    _write(tmp_path, "scout-config.yaml", "schema_version: 1\nuser:\n  name: Sam Rivera\n  email: sam@example.com\n")
    assert psd._owner_keys(tmp_path) == ["Sam Rivera", "", "sam@example.com"]

    def broken(*_: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(psd.scout_config, "load_config", broken)
    assert psd._owner_keys(tmp_path) == []


def test_a_failing_people_section_is_empty(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import pre_session_data as psd

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(kbs, "people_context", broken)
    assert psd.get_kb_sections(vault, "owner", {}, None, DAY)[1] == {}


def test_failures_inside_a_section_are_contained(
    people_vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scout.kb.structure

    graph = _graph(people_vault)

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(kbs, "leave_state", broken)
    assert kbs.people_context(graph, DAY)["on_leave"] == []  # one bad note never sinks the section
    _write(tmp_path, "note.md", "---\nname: x\n---\n")
    monkeypatch.setattr(scout.kb.structure, "split_page", broken)
    assert kbs.read_frontmatter(tmp_path / "note.md") == {}


def test_an_empty_front_page_is_skipped(vault: Path) -> None:
    (vault / f"{PROJECTS}/gateway/gateway.md").write_text("", encoding="utf-8")
    rows = kbs.project_knowledge(vault, _labels(vault), full=True)["projects"]
    assert [r["project"] for r in rows] == ["widgets"]


def test_an_unreadable_daily_file_gives_no_items(tmp_path: Path) -> None:
    (tmp_path / "action-items" / "action-items-2026-04-14.md").mkdir(parents=True)  # a folder, not a file
    assert kbs.items_text_for(tmp_path, DAY) == ""


def test_old_fields_alone_over_the_cap_are_left_whole() -> None:
    dates = {f"knowledge-base/n{i:05}.md": {"last_updated": "2026-01-01"} for i in range(5000)}
    data = {"kb_file_dates": dates, "people_context": {"on_leave": [], "relevant": []}}
    out = kbs.fit_budget(data)
    assert out["kb_file_dates"] == dates and _size(out) > kbs.SESSION_CONTEXT_MAX_BYTES


# ----- one file per project map ------------------------------------------------------


def _maps(*names: str) -> dict:
    rows = [
        {"project": n, "path": f"p/{n}.md", "visibility": "private", "as_of": None, "go_deeper": ["- a"] * 5}
        | {"knowledge": [{"path": f"p/{n}/knowledge/x.md"}], "knowledge_total": 1}
        for n in names
    ]
    return {"project_knowledge": {"projects": rows, "total": len(rows), "truncated": False}, "lab": {"threads": []}}


def test_each_project_map_goes_to_its_own_file_and_nothing_is_lost(tmp_path: Path) -> None:
    cache = tmp_path / ".scout-cache"
    data = _maps("widgets", "gateway")
    out = kbs.split_project_maps(data, cache)
    assert data == _maps("widgets", "gateway")  # the input is left alone
    assert out["lab"] == data["lab"] and out["project_knowledge"]["total"] == 2
    for row, whole in zip(out["project_knowledge"]["projects"], data["project_knowledge"]["projects"], strict=True):
        assert "go_deeper" not in row and "knowledge" not in row
        assert row["visibility"] == "private" and row["knowledge_total"] == 1
        assert json.loads((tmp_path / row["map"]).read_text(encoding="utf-8")) == whole


def test_a_map_in_its_own_file_is_not_cut_to_the_contexts_budget(tmp_path: Path) -> None:
    from scout.scripts import pre_session_data as psd

    data = _maps(*(f"project-{n:02d}" for n in range(40)))["project_knowledge"]
    for row in data["projects"]:
        row["knowledge"] = [{"path": f"p/{row['project']}/knowledge/{'n' * 60}-{i}.md"} for i in range(40)]
    out = tmp_path / ".scout-cache" / "session-context.json"
    ctx = psd.SessionContext(session_type="briefing", generated_at="2026-04-15T09:00:00+00:00", project_knowledge=data)
    psd.write_context(ctx, out)
    section = json.loads(out.read_text(encoding="utf-8"))["project_knowledge"]
    assert section["total"] == len(section["projects"]) == 40 and section["truncated"] is False
    whole = json.loads((tmp_path / section["projects"][0]["map"]).read_text(encoding="utf-8"))
    assert whole == data["projects"][0]


def test_short_rows_over_the_budget_gain_no_empty_lists(tmp_path: Path) -> None:
    out = kbs.split_project_maps(_maps(*(f"project-{n:03d}" for n in range(50))), tmp_path / ".scout-cache")
    trimmed = kbs._trim_projects(out["project_knowledge"], 4_000)
    assert trimmed["truncated"] is True and 0 < len(trimmed["projects"]) < 50
    assert all("map" in r and "go_deeper" not in r for r in trimmed["projects"])


def test_a_project_no_longer_listed_loses_its_map_file(tmp_path: Path) -> None:
    cache = tmp_path / ".scout-cache"
    kbs.split_project_maps(_maps("widgets", "gateway"), cache)
    kbs.split_project_maps(_maps("gateway"), cache)
    assert [p.name for p in (cache / kbs.PROJECT_MAPS_DIR).iterdir()] == ["gateway.json"]
    kbs.split_project_maps(_maps(), cache)
    assert list((cache / kbs.PROJECT_MAPS_DIR).iterdir()) == []


def test_a_map_that_cannot_be_written_stays_in_the_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = kbs.safe_write.atomic_write_text

    def refuse_widgets(path: Path, text: str) -> None:
        if path.name == "widgets.json":
            raise OSError("disk full")
        real(path, text)

    monkeypatch.setattr(kbs.safe_write, "atomic_write_text", refuse_widgets)
    data = _maps("widgets", "gateway")
    widgets, gateway = kbs.split_project_maps(data, tmp_path / ".scout-cache")["project_knowledge"]["projects"]
    assert widgets == data["project_knowledge"]["projects"][0]
    assert "map" in gateway


def test_no_folder_for_the_maps_leaves_the_context_whole(tmp_path: Path) -> None:
    cache = tmp_path / ".scout-cache"
    cache.mkdir()
    (cache / kbs.PROJECT_MAPS_DIR).write_text("a file in the way")
    assert kbs.split_project_maps(_maps("widgets"), cache) == _maps("widgets")
    (cache / kbs.PROJECT_MAPS_DIR).unlink()
    (tmp_path / "elsewhere").mkdir()
    (cache / kbs.PROJECT_MAPS_DIR).symlink_to(tmp_path / "elsewhere")
    assert kbs.split_project_maps(_maps("widgets"), cache) == _maps("widgets")
    assert kbs.split_project_maps({"project_knowledge": {}}, cache) == {"project_knowledge": {}}


def test_the_written_context_points_at_maps_that_exist(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.scripts import pre_session_data as psd

    monkeypatch.setattr(psd, "get_pr_authored", lambda: [])
    monkeypatch.setattr(psd, "get_pr_review_requested", lambda: [])
    ctx = psd.gather("briefing", scout_dir=vault, now=dt.datetime(2026, 4, 15, 9, 0, tzinfo=dt.UTC))
    out = tmp_path / ".scout-cache" / "session-context.json"
    psd.write_context(ctx, out)
    rows = json.loads(out.read_text(encoding="utf-8"))["project_knowledge"]["projects"]
    assert {r["project"] for r in rows} == {"widgets", "gateway"}
    wholes = {r["project"]: r for r in ctx.project_knowledge["projects"]}
    for row in rows:
        assert json.loads((tmp_path / row["map"]).read_text(encoding="utf-8")) == wholes[row["project"]]
