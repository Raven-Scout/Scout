"""Session kinds and work links (kb usage, part 5)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scout.kb.usage import sessions
from scout.kb.usage.catalogue import Catalogue, Project
from scout.kb.usage.extract import Write
from scout.kb.usage.sessions import context_links, linked_projects, session_kind, work_links

HOME = Path("/home/u")
VAULT = Path("/vault")
PDIR = "knowledge-base/projects"
NOPROMPT = Path("/nonexistent/transcript.jsonl")


def P(slug="atlas", name=None, aliases=(), repos=None) -> Project:
    return Project(slug, f"{PDIR}/{slug}/{slug}.md", name, tuple(aliases), repos, False)


def kind(**kw):
    args = dict(
        origin_cwd="/code/atlas-api",
        project_key="/code/atlas-api",
        is_scout_run=False,
        title=None,
        transcript=NOPROMPT,
        roots=[VAULT],
        home=HOME,
    )
    args.update(kw)
    return session_kind(**args)


def test_temp_cwd_excluded():
    assert kind(origin_cwd="/private/tmp/eval-x") is None
    assert kind(origin_cwd="/tmp/x") is None
    assert kind(origin_cwd="/private/var/folders/ab/cd/T/x") is None


def test_gettempdir_excluded(tmp_path):
    assert kind(origin_cwd=str(tmp_path / "x")) is None


def test_empty_cwd_excluded():
    assert kind(origin_cwd="", project_key="") is None
    assert kind(origin_cwd="  ", project_key="") is None
    assert sessions.excluded_cwd("", HOME) and not sessions.excluded_cwd("/code/atlas-api", HOME)


def test_tmpfoo_is_not_under_tmp():
    assert kind(origin_cwd="/tmpfoo/atlas-api", project_key="/tmpfoo/atlas-api") == "owner:atlas-api"


def test_scout_worktrees_excluded():
    assert kind(origin_cwd=str(HOME / ".scout-worktrees/wt/sub")) is None


def test_run_by_title():
    assert kind(origin_cwd=str(VAULT), is_scout_run=True, title="scout-research-20261124-0300") == "run:research"


def test_run_title_mode_may_hold_hyphens():
    t = "scout-morning-consolidation-20261124-0300"
    assert kind(origin_cwd=str(VAULT), is_scout_run=True, title=t) == "run:morning-consolidation"


def test_run_by_prompt(tmp_path):
    tr = tmp_path / "t.jsonl"
    msg = {"message": {"role": "user", "content": "Your run mode is `morning-consolidation`"}}
    tr.write_text(json.dumps(msg) + "\n", encoding="utf-8")
    assert kind(origin_cwd=str(VAULT / "sub"), transcript=tr) == "run:morning-consolidation"


def test_run_flag_without_a_mode_falls_back_to_owner():
    assert kind(origin_cwd=str(VAULT), project_key=str(VAULT), is_scout_run=True, title="custom") == "owner:vault"


def test_scout_run_outside_roots_is_owner():
    got = kind(is_scout_run=True, title="scout-research-20261124-0300")
    assert got == "owner:atlas-api"


def test_owner_in_other_repo():
    assert kind(origin_cwd="/code/atlas-api/sub") == "owner:atlas-api"


def test_owner_falls_back_to_cwd_name():
    assert kind(origin_cwd="/code/cedar", project_key="") == "owner:cedar"


def test_repo_name_matches_slug_or_alias():
    projects = {"atlas": P(aliases=("Atlas API",)), "beacon": P("beacon")}
    assert linked_projects("/code/Atlas_API", projects, [VAULT], HOME) == {"atlas"}
    assert linked_projects("/code/beacon", projects, [VAULT], HOME) == {"beacon"}
    assert linked_projects("/code/elsewhere", projects, [VAULT], HOME) == set()


def test_repo_name_matches_name():
    assert linked_projects("/code/atlas-api", {"atlas": P(name="Atlas API")}, [VAULT], HOME) == {"atlas"}


def test_repo_field_list_and_home_relative():
    projects = {"cedar": P("cedar", repos=("~/src/x",))}
    assert linked_projects("/home/u/src/x", projects, [VAULT], HOME) == {"cedar"}
    assert linked_projects("/home/u/src/y", projects, [VAULT], HOME) == set()


def test_repo_field_folder_name_and_bare_tilde():
    projects = {"cedar": P("cedar", repos=("Cedar_Web", "~"))}
    assert linked_projects("/code/cedar-web", projects, [VAULT], HOME) == {"cedar"}
    assert linked_projects("/home/u", projects, [VAULT], HOME) == {"cedar"}


def test_repo_empty_list_disables_name_match():
    assert linked_projects("/code/atlas", {"atlas": P(repos=())}, [VAULT], HOME) == set()


def test_repo_list_keeps_name_match():
    assert linked_projects("/code/atlas", {"atlas": P(repos=("other",))}, [VAULT], HOME) == {"atlas"}


def test_vault_is_never_a_linked_repo():
    assert linked_projects(str(VAULT), {"scout": P("scout")}, [VAULT], HOME) == set()
    assert linked_projects(str(VAULT / "sub" / "scout"), {"scout": P("scout")}, [VAULT], HOME) == set()


def test_empty_or_rootless_project_key():
    assert linked_projects("", {"atlas": P()}, [VAULT], HOME) == set()
    assert linked_projects("/", {"atlas": P()}, [VAULT], HOME) == set()


def cat(*projects: Project) -> Catalogue:
    return Catalogue({p.slug: p for p in projects}, frozenset(), frozenset())


def links(writes, *, kind="owner:atlas-api", project_key="/code/atlas-api", ctx=None, catalogue=None):
    return work_links(
        session="s1",
        kind=kind,
        project_key=project_key,
        first_at="2026-11-24T08:00:00Z",
        writes=writes,
        catalogue=catalogue or cat(P("atlas", aliases=("atlas-api",)), P("beacon"), P("cedar")),
        projects_dir=PDIR,
        roots=[VAULT],
        home=HOME,
        action_item_links=ctx or (lambda rel: set()),
    )


def w(path, at="2026-11-24T09:00:00Z"):
    return Write("s1", "t", path, at)


def test_write_under_project_is_work():
    out = links([w(f"{PDIR}/atlas/knowledge/x.md")], project_key="/code/other")
    assert [(x.project, x.how) for x in out] == [("atlas", "wrote")]
    assert out[0].detail == [f"{PDIR}/atlas/knowledge/x.md"]


def test_write_to_unknown_project_or_elsewhere_is_ignored():
    assert links([w(f"{PDIR}/zed/zed.md"), w("other/file.md"), w(PDIR)], project_key="") == []


def test_absolute_write_is_dropped():
    assert links([w("/code/atlas-api/x.py")], project_key="/code/other") == []


def test_wrote_at_is_the_earliest_and_detail_is_deduped():
    out = links(
        [
            w(f"{PDIR}/atlas/a.md", "2026-11-24T10:00:00Z"),
            w(f"{PDIR}/atlas/b.md", "2026-11-24T07:30:00+00:00"),
            w(f"{PDIR}/atlas/a.md", "2026-11-24T11:00:00Z"),
        ],
        project_key="",
    )
    assert out[0].at == "2026-11-24T07:30:00+00:00"
    assert out[0].detail == [f"{PDIR}/atlas/a.md", f"{PDIR}/atlas/b.md"]


def test_unparseable_timestamps_do_not_win():
    out = links([w(f"{PDIR}/atlas/a.md", "garbage"), w(f"{PDIR}/atlas/b.md", "2026-11-24T10:00:00Z")], project_key="")
    assert out[0].at == "2026-11-24T10:00:00Z"


def test_action_item_context_write_links_project():
    rel = "action-items/context/item.md"
    out = links([w(rel)], project_key="", ctx=lambda r: {f"{PDIR}/cedar/cedar.md", f"{PDIR}/cedar/knowledge/x.md"})
    assert [(x.project, x.how, x.detail) for x in out] == [("cedar", "wrote", [rel])]


def test_one_session_several_projects():
    out = links([w(f"{PDIR}/atlas/a.md"), w(f"{PDIR}/cedar/c.md")], project_key="")
    assert {x.project for x in out} == {"atlas", "cedar"}


def test_project_written_and_linked_through_context_is_one_link():
    out = links(
        [w(f"{PDIR}/atlas/a.md"), w("action-items/context/i.md")],
        project_key="",
        ctx=lambda r: {f"{PDIR}/atlas/atlas.md"},
    )
    assert len(out) == 1 and len(out[0].detail) == 2


def test_repo_link_carries_the_folder_name_and_first_at():
    out = links([])
    assert [(x.project, x.how, x.detail, x.at) for x in out] == [
        ("atlas", "repo", ["atlas-api"], "2026-11-24T08:00:00Z")
    ]


def test_run_sessions_get_no_repo_links():
    assert links([], kind="run:research", project_key="/code/atlas-api") == []


def test_wrote_precedes_repo_links():
    out = links([w(f"{PDIR}/cedar/c.md")])
    assert [(x.project, x.how) for x in out] == [("cedar", "wrote"), ("atlas", "repo")]


def test_gettempdir_helper_is_component_wise():
    assert sessions._under(Path("/tmpfoo"), Path("/tmp")) is False
    assert sessions._under(Path("/tmp/a"), Path("/tmp")) is True


# ----- context_links ---------------------------------------------------------


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    page = tmp_path / PDIR / "atlas" / "atlas.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\nname: Atlas\ntype: project\n---\n# Atlas\n", encoding="utf-8")
    other = tmp_path / "knowledge-base" / "notes" / "loose.md"
    other.parent.mkdir(parents=True)
    other.write_text("# Loose\n", encoding="utf-8")
    ctx = tmp_path / "action-items" / "context"
    ctx.mkdir(parents=True)
    (ctx / "a.md").write_text("See [[atlas]], [[Atlas|the api]], [[nothing-here]] and [[loose]].\n", encoding="utf-8")
    return tmp_path


def test_context_links_resolve_to_pages_and_memoise(vault):
    fn = context_links(vault)
    got = fn("action-items/context/a.md")
    assert f"{PDIR}/atlas/atlas.md" in got
    assert "knowledge-base/notes/loose.md" in got  # a non-front page is returned; work_links ignores it
    (vault / "action-items/context/a.md").unlink()
    assert fn("action-items/context/a.md") == got


def test_context_links_unreadable_file_is_empty(vault):
    fn = context_links(vault)
    assert fn("action-items/context/missing.md") == set()


def test_context_links_non_utf8_file_is_empty(vault):
    (vault / "action-items/context/bin.md").write_bytes(b"\xff\xfe[[atlas]]")
    assert context_links(vault)("action-items/context/bin.md") == set()


def test_context_links_graph_failure_is_empty(vault, monkeypatch):
    import scout.kb.read as read

    def boom(*a, **k):
        raise RuntimeError("no graph")

    monkeypatch.setattr(read, "load_graph", boom)
    assert context_links(vault)("action-items/context/a.md") == set()
