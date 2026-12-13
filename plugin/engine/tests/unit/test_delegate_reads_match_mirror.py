"""A delegate reads exactly what its mirror would hold, on every read path.

``scoutctl mcp serve`` (``get``, ``search``, ``related``, ``links``, ``list``, ``info``, ``changes``),
``scoutctl query`` and ``scoutctl kb read | search | files | stat`` as a ``delegate:<id>`` reader serve
the delegate's view (:mod:`scout.delegate_view`): the vault's ``HEAD`` as :func:`scout.delegate_mirror.plan`
mirrors it, so never text the owner hasn't committed, never a line that names a note hidden from the
delegate, and never a frontmatter key no delegate is served (``subject:``). Owner, autonomous and
``elsewhere`` readers still read the working tree.

Built on the anonymised privacy fixture vault (Alex / Priya / Sam stand-ins): ``sam`` is private, so
hidden from the normal-only delegate ``gemini`` and seen by ``duet`` (``include_private: true``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import delegate_mirror as dm
from scout import delegate_view as dv
from scout import mcp_server as ms
from scout import repo_sync as rs
from scout.cli import app
from scout.kb import agent_query as aq
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.outbound import clear_cache
from scout.scripts import privacy_migrate

from .privacy_vault_helpers import build_privacy_vault, git, git_env

runner = CliRunner()

DELEGATES_BLOCK = """\
  delegates:
    gemini: {}
    duet:
      include_private: true
"""
TOKENS = {"gemini": "scout_gemini-token", "duet": "scout_duet-token", "antigravity": "scout_ag-token"}
TOKEN_LINES = "\n".join(f"{agent} {ms.token_hash(tok)}" for agent, tok in TOKENS.items())

PLAN = "knowledge-base/topics/launch/launch-plan.md"
PRIYA = "knowledge-base/people/priya.md"
WIDGET = "knowledge-base/projects/widget/widget.md"
UNCOMMITTED = "knowledge-base/topics/launch/uncommitted.md"
PLAN_TEXT = """\
---
name: launch-plan
type: topic
status: active
subject: knowledge-base/people/priya.md
---

# Launch plan

Kickoff is on Monday.
Ask [[sam]] about the vendor contract.
Sammy prefers a call for renewals.
Shipping is next week.
"""
DRAFT = "DRAFTONLY-5Q8W"  # text in the working tree, never committed
COMMIT_SUBJECT = "Ask Sammy about the renewal"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    clear_cache()
    clear_frontmatter_cache()
    home = tmp_path / "home"  # the state-signing key and any secrets go here, never to the real home
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    v = build_privacy_vault(tmp_path / "v").resolve()
    for key, value in git_env().items():
        if key.startswith("GIT_"):
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.setenv(rs.TEST_VAULT_ENV, str(v))
    for key in ("SCOUT_MODE", "SCOUT_READER", "SCOUT_AGENT"):
        monkeypatch.delenv(key, raising=False)
    config = v / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    (v / PLAN).parent.mkdir(parents=True)
    (v / PLAN).write_text(PLAN_TEXT, encoding="utf-8")
    with (v / ".gitignore").open("a", encoding="utf-8") as gi:
        gi.write(".scout-logs/\n.scout-cache/\n")
    git(v, "add", "-A")
    git(v, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "list delegates")
    with (v / PLAN).open("a", encoding="utf-8") as fh:
        fh.write("Owner's note in passing.\n")
    git(v, "add", "-A")
    git(v, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", COMMIT_SUBJECT)
    privacy_migrate.accept(v)
    # What the owner hasn't committed: an edit to a mirrored note, a new note, and a new relationship.
    with (v / PLAN).open("a", encoding="utf-8") as fh:
        fh.write(f"Not committed yet: {DRAFT}.\n")
    (v / UNCOMMITTED).write_text(f"---\nname: uncommitted\ntype: topic\n---\n\n# Uncommitted\n\n{DRAFT}\n", "utf-8")
    priya = (v / PRIYA).read_text(encoding="utf-8")
    (v / PRIYA).write_text(
        priya.replace("relationships:\n", 'relationships:\n  - type: works_on\n    target: "[[launch-plan]]"\n'),
        encoding="utf-8",
    )
    return v


def mirrored(vault: Path, delegate: str) -> dict[str, str]:
    """``path -> text`` of every text file the delegate's mirror of HEAD holds."""
    blobs = dm.BlobReader(vault)
    try:
        the_plan = dm.plan(vault, dm._head(vault), delegate, blobs)[0]
        out = {}
        for f in the_plan.files:
            if f.mode == dm.SYMLINK_MODE:
                continue
            data = f.data if f.data is not None else blobs.read(f.sha)
            try:
                out[f.path] = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
        return out
    finally:
        blobs.close()


def server(vault: Path) -> ms.ScoutMCP:
    return ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "test"), {})


def tool(srv: ms.ScoutMCP, verb: str, agent: str, **arguments: Any) -> dict[str, Any]:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": verb, "arguments": arguments}}
    resp = srv.handle("POST", ms.ENDPOINT, {"Authorization": f"Bearer {TOKENS[agent]}"}, json.dumps(message).encode())
    assert resp.status == 200, resp.body
    envelope: dict[str, Any] = resp.body["result"]["structuredContent"]
    return envelope


# ----- the mirror itself ---------------------------------------------------------------------------


def test_the_mirror_drops_subject_and_the_lines_that_name_a_hidden_note(vault: Path) -> None:
    gemini = mirrored(vault, "gemini")[PLAN]
    assert "subject:" not in gemini
    assert "name: launch-plan" in gemini and "status: active" in gemini
    assert "[[sam]]" not in gemini and "Sammy" not in gemini
    assert "Kickoff is on Monday." in gemini and "Shipping is next week." in gemini
    assert DRAFT not in gemini
    duet = mirrored(vault, "duet")[PLAN]
    assert "subject:" not in duet  # whatever the delegate may see
    assert "[[sam]]" in duet and "Sammy" in duet


def test_a_subject_key_the_line_rule_cant_reach_leaves_the_note_out() -> None:
    text = '---\nname: x\n"subject": knowledge-base/people/priya.md\n---\n\nBody.\n'
    scan = dm.Scanner(dm.terms_of([]))
    out = dm.redact_lines(text, scan, markdown=True, rel="knowledge-base/topics/x.md")
    assert out is not None and "subject" not in out[0] and out[1] == 1
    flow = "---\n{name: x, subject: knowledge-base/people/priya.md}\n---\n\nBody.\n"
    assert dm.redact_lines(flow, scan, markdown=True, rel="knowledge-base/topics/x.md") is None


# ----- MCP ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("agent", ["gemini", "duet"])
def test_get_serves_the_mirrors_text_and_frontmatter(vault: Path, agent: str) -> None:
    out = tool(server(vault), "get", agent, ref=PLAN)
    assert out["ok"], out
    fm, body = aq._split(mirrored(vault, agent)[PLAN])
    assert out["results"]["body"] == body
    assert out["results"]["frontmatter"] == aq._scalar(fm)
    assert "subject" not in out["results"]["frontmatter"]
    assert DRAFT not in json.dumps(out)


def test_get_by_name_reads_the_mirror_too(vault: Path) -> None:
    out = tool(server(vault), "get", "gemini", ref="priya")
    assert out["ok"], out
    assert out["results"]["body"] == aq._split(mirrored(vault, "gemini")[PRIYA])[1]
    assert "[[sam]]" not in json.dumps(out)


def test_get_of_a_note_not_yet_committed_is_refused_like_a_hidden_one(vault: Path) -> None:
    out = tool(server(vault), "get", "gemini", ref=UNCOMMITTED)
    assert out["ok"] is False and out["error"]["kind"] == "denied"


def test_search_finds_and_quotes_only_what_the_mirror_holds(vault: Path) -> None:
    srv = server(vault)
    for words in ("Sammy", "vendor contract", DRAFT):
        out = tool(srv, "search", "gemini", query=words, scope="all")
        assert out["results"] == [] and out["total_matching_notes"] == 0, (words, out)
    hit = tool(srv, "search", "gemini", query="Kickoff Monday")
    assert [r["path"] for r in hit["results"]] == [PLAN]
    assert [s["text"] for s in hit["results"][0]["snippets"]] == ["Kickoff is on Monday."]
    assert tool(srv, "search", "duet", query=DRAFT, scope="all")["results"] == []


def test_links_list_and_info_follow_the_mirror(vault: Path) -> None:
    srv = server(vault)
    links = tool(srv, "links", "gemini", ref=PRIYA)
    assert "sam" not in json.dumps(links["results"]).lower().replace("sammy", "")
    listed = tool(srv, "list", "gemini", folder="knowledge-base/topics/launch")
    assert [n["path"] for n in listed["results"]["notes"]] == [PLAN]
    info = tool(srv, "info", "gemini")
    view = mirrored(vault, "gemini")
    assert sum(info["results"]["notes_visible"].values()) == len([p for p in view if p.endswith(".md")])
    assert info["vault"] == str(vault)


def test_related_never_walks_a_relationship_the_owner_hasnt_committed(vault: Path) -> None:
    srv = server(vault)
    out = tool(srv, "related", "gemini", name="priya")
    assert "launch-plan" not in json.dumps(out)


def test_changes_shows_a_delegate_no_commit_subject_author_or_unmirrored_note(vault: Path) -> None:
    out = tool(server(vault), "changes", "gemini", since="1d", limit=50)
    assert out["results"], out
    view = set(mirrored(vault, "gemini"))
    for row in out["results"]:
        assert row["subject"] == aq.DELEGATE_SUBJECT
        assert row["author"] is None
        assert {n["path"] for n in row["notes"]} <= view
    assert COMMIT_SUBJECT not in json.dumps(out)


# ----- the CLI -----------------------------------------------------------------------------------


def test_query_get_as_a_delegate_serves_the_mirror(vault: Path) -> None:
    result = runner.invoke(app, ["query", "get", PLAN, "--as", "gemini", "--repo", str(vault)])
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["results"]["body"] == aq._split(mirrored(vault, "gemini")[PLAN])[1]


def test_kb_read_and_search_as_a_delegate_serve_the_mirror(vault: Path) -> None:
    env = {"SCOUT_READER": "delegate:gemini"}
    read = runner.invoke(app, ["kb", "read", PLAN, "--repo", str(vault)], env=env)
    assert read.exit_code == 0, read.output
    assert read.stdout == mirrored(vault, "gemini")[PLAN]
    found = runner.invoke(app, ["kb", "search", "Sammy|DRAFTONLY", "--repo", str(vault), "--json"], env=env)
    assert "Sammy" not in found.stdout and DRAFT not in found.stdout
    files = runner.invoke(app, ["kb", "files", "--repo", str(vault), "--json"], env=env)
    assert files.exit_code == 0, files.output
    assert UNCOMMITTED not in files.stdout


# ----- other readers, and failing closed ------------------------------------------------------------


def test_owner_and_elsewhere_readers_still_read_the_working_tree(vault: Path) -> None:
    out = tool(server(vault), "get", "antigravity", ref=PLAN)  # not a delegate: reads as elsewhere
    assert out["reader"] == "elsewhere"
    assert DRAFT in out["results"]["body"] and "subject" in out["results"]["frontmatter"]
    owner = runner.invoke(app, ["kb", "read", PLAN, "--repo", str(vault)], env={"SCOUT_READER": "owner"})
    assert DRAFT in owner.stdout and "subject:" in owner.stdout


def test_a_delegate_the_committed_config_doesnt_list_reads_nothing(vault: Path) -> None:
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + "    codex: {}\n", encoding="utf-8")
    result = runner.invoke(app, ["query", "get", PLAN, "--as", "codex", "--repo", str(vault)])
    assert result.exit_code == 3, result.output
    assert json.loads(result.stdout)["error"]["kind"] == "view_unavailable"


def test_the_view_is_rebuilt_when_head_moves(vault: Path) -> None:
    first = dv.root_for(vault, "delegate:gemini")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "commit the draft")
    second = dv.root_for(vault, "delegate:gemini")
    assert first != second
    assert DRAFT in (second / PLAN).read_text(encoding="utf-8")
    assert dv.root_for(vault, "delegate:gemini") == second  # unchanged HEAD: the same view, not rebuilt


def test_kb_read_takes_a_path_spelled_from_the_vault(vault: Path) -> None:
    env = {"SCOUT_READER": "delegate:gemini"}
    read = runner.invoke(app, ["kb", "read", str(vault / PLAN), "--repo", str(vault)], env=env)
    assert read.exit_code == 0, read.output
    assert read.stdout == mirrored(vault, "gemini")[PLAN]
    stat = runner.invoke(app, ["kb", "stat", str(vault / PLAN), "--repo", str(vault), "--json"], env=env)
    assert stat.exit_code == 0, stat.output


def test_an_unchanged_file_is_linked_from_the_last_view_and_old_views_go(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dv, "KEEP", 1)
    first = dv.root_for(vault, "delegate:gemini")
    inode = (first / WIDGET).stat().st_ino
    stale = first.parent / ".build-left-by-a-dead-build"
    stale.mkdir()
    os.utime(stale, (0, 0))
    (first / ".scout-cache").mkdir(exist_ok=True)
    (first / ".scout-cache" / "privacy-index.json").write_text('{"kept": true}', encoding="utf-8")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "commit the draft")
    second = dv.root_for(vault, "delegate:gemini")
    assert (second / WIDGET).stat().st_ino == inode  # the same text: hard-linked from the last view
    assert not first.exists()  # KEEP is 1
    assert (second / ".scout-cache" / "privacy-index.json").read_text(encoding="utf-8") == '{"kept": true}'
    (vault / "inbox.md").write_text("changed\n", encoding="utf-8")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "again")
    third = dv.root_for(vault, "delegate:gemini")
    left = sorted(p.name for p in third.parent.iterdir() if not p.name.startswith("."))
    assert left == [third.name] and not stale.exists()


def test_a_vault_with_no_commits_reads_a_delegate_nothing(tmp_path: Path) -> None:
    vault = tmp_path / "fresh"
    vault.mkdir()
    (vault / "scout-config.yaml").write_text("privacy:\n" + DELEGATES_BLOCK, encoding="utf-8")
    (vault / "note.md").write_text("# Note\n", encoding="utf-8")
    with pytest.raises(dv.ViewError, match="isn't a git repository"):
        dv.root_for(vault, "delegate:gemini")
    git(vault, "init", "-q", "-b", "main")
    with pytest.raises(dv.ViewError) as raised:
        dv.root_for(vault, "delegate:gemini")
    assert raised.value.code == "no_commits"
    env = {"SCOUT_READER": "delegate:gemini"}
    read = runner.invoke(app, ["kb", "read", "note.md", "--repo", str(vault), "--json"], env=env)
    assert read.exit_code == 3 and "refused" in read.stdout


def test_a_reader_that_isnt_a_plain_delegate_reads_the_vault(vault: Path) -> None:
    for reader in ("owner", "autonomous", "elsewhere", "delegate:not-listed"):
        assert dv.root_for(vault, reader) == vault
    view = dv.root_for(vault, "delegate:gemini")
    assert dv.root_for(view, "delegate:gemini") == view  # a view (or a mirror clone) is read as it is
