"""``scoutctl mcp serve --inbox``: a delegate's agent proposes changes over MCP, for the owner to review.

The privacy fixture vault, with ``duet`` (include_private) and ``gemini`` listed as delegates, a local bare
repository as duet's inbox, and the agent's clone of it on the server. A proposal goes through
:func:`scout.delegate_inbox.propose`, so the owner's ``inbox pull`` takes it like any other.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import delegate_inbox as di
from scout import delegate_mirror as dm
from scout import delegate_proposals as dp
from scout import mcp_server as ms
from scout.cli import app
from scout.kb.ontology import clear_frontmatter_cache
from tests.unit.privacy_vault_helpers import build_privacy_vault, git_env

runner = CliRunner()
PRIYA = "knowledge-base/people/priya.md"
SAM = "knowledge-base/people/sam.md"
# Notes only one agent reads (delegate_scope), as a note edit needs: Priya's note is read by both agents.
DUETS = "knowledge-base/people/ana.md"
DUETS_TEXT = (
    "---\nname: ana\ntype: person\nvisibility: normal\ndelegate_scope: [duet]\n---\n\n# Ana\n\n"
    "Engineer at example-org, on the widget project.\nShe reviews every release.\n"
)
GEMINIS = "knowledge-base/people/ben.md"
GEMINIS_TEXT = (
    "---\nname: ben\ntype: person\nvisibility: normal\ndelegate_scope: [gemini]\n---\n\n# Ben\n\n"
    "Designer at example-org.\n"
    "Pairs with [[sam]] at example-org on the widget.\n"
)
DELEGATES_BLOCK = """\
  delegates:
    gemini: {}
    duet:
      include_private: true
"""
TOKENS = {"duet": "scout_duet-token", "gemini": "scout_gemini-token", "stranger": "scout_stranger-token"}
TOKEN_LINES = "\n".join(f"{agent} {ms.token_hash(tok)}" for agent, tok in TOKENS.items())


def _run(*args: str) -> str:
    return subprocess.run(list(args), capture_output=True, check=True, text=True, env=git_env()).stdout.strip()


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"  # the inbox state key goes here, never to the real home
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for key, value in git_env().items():
        if key.startswith("GIT_"):
            monkeypatch.setenv(key, value)
    for key in ("SCOUT_MODE", "SCOUT_READER", "SCOUT_INBOX_DIR", "SCOUT_DATA_DIR", ms.INBOXES_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(di.ALLOW_LOCAL_ENV, "1")  # a local bare inbox: tests only
    clear_frontmatter_cache()
    v = build_privacy_vault(tmp_path)
    config = v / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    # Committed, as a real vault's is: what a delegate was shown is read under the committed config too.
    for rel, text in ((DUETS, DUETS_TEXT), (GEMINIS, GEMINIS_TEXT)):
        (v / rel).write_text(text, encoding="utf-8")
    _run("git", "-C", str(v), "add", "-A")
    _run("git", "-C", str(v), "-c", "commit.gpgsign=false", "commit", "-qm", "list the delegates", "--no-verify")
    links = {
        d: dm.DelegateLink(id=d, remote=str(tmp_path / f"{d}-mirror.git"), linked_at="2026-11-19T00:00:00Z",
                           account_unshared=True)
        for d in ("duet", "gemini")
    }  # fmt: skip
    dm.save_links(v, links)
    return v


@pytest.fixture
def inbox(vault: Path, tmp_path: Path) -> Path:
    bare = tmp_path / "duet-inbox.git"
    _run("git", "init", "-q", "--bare", "-b", "main", str(bare))
    _run("git", "-C", str(bare), "config", "uploadpack.allowFilter", "true")
    di.link(vault, "duet", str(bare))
    return bare


@pytest.fixture
def clone(inbox: Path, tmp_path: Path) -> Path:
    c = tmp_path / "server" / "inbox-duet"
    c.parent.mkdir()
    _run("git", "clone", "-q", str(inbox), str(c))
    return c


@pytest.fixture
def server(vault: Path, clone: Path) -> ms.ScoutMCP:
    store = ms.TokenStore.parse(TOKEN_LINES, "test")
    return ms.ScoutMCP(vault, store, {}, inboxes=ms.inbox_clones([f"duet={clone}"], {}, store, vault))


def rpc(srv: ms.ScoutMCP, method: str, params: dict[str, Any] | None = None, agent: str = "duet") -> Any:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    resp = srv.handle("POST", ms.ENDPOINT, {"Authorization": f"Bearer {TOKENS[agent]}"}, json.dumps(message).encode())
    assert resp.status == 200, resp.body
    return resp.body


def tool(srv: ms.ScoutMCP, name: str, agent: str = "duet", **arguments: Any) -> dict[str, Any]:
    body = rpc(srv, "tools/call", {"name": name, "arguments": arguments}, agent)
    assert "result" in body, body
    result: dict[str, Any] = body["result"]
    return result


def _main_files(bare: Path) -> set[str]:
    out = subprocess.run(["git", "-C", str(bare), "ls-tree", "-r", "--name-only", "main"], capture_output=True)
    return set(out.stdout.decode().split()) if out.returncode == 0 else set()


# ----- who may propose ---------------------------------------------------------------------------


def test_only_an_agent_with_an_inbox_is_offered_the_propose_tools(server: ms.ScoutMCP) -> None:
    duet = [t["name"] for t in rpc(server, "tools/list")["result"]["tools"]]
    gemini = [t["name"] for t in rpc(server, "tools/list", agent="gemini")["result"]["tools"]]
    assert duet == [
        *gemini,
        "propose_note_edit",
        "propose_observation",
        "propose_document",
        "propose_task_update",
    ]
    assert not any(n.startswith("propose") for n in gemini)
    for t in rpc(server, "tools/list")["result"]["tools"]:
        if t["name"].startswith("propose"):
            assert t["annotations"]["readOnlyHint"] is False and t["annotations"]["destructiveHint"] is False
    assert "propose_note_edit" in rpc(server, "initialize")["result"]["instructions"]
    assert "propose" not in rpc(server, "initialize", agent="gemini")["result"]["instructions"]
    refused = rpc(server, "tools/call", {"name": "propose_observation", "arguments": {"text": "x"}}, "gemini")
    assert refused["error"]["code"] == ms.INVALID_PARAMS


def test_an_agent_that_isnt_a_delegate_is_refused_even_with_an_inbox(vault: Path, clone: Path) -> None:
    srv = ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "t"), {}, inboxes={"stranger": clone})
    out = tool(srv, "propose_observation", "stranger", text="A deadline moved")
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "not_a_delegate"
    pinned = ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "t"), {"SCOUT_READER": "elsewhere"},
                         inboxes={"duet": clone})  # fmt: skip
    assert tool(pinned, "propose_observation", text="x")["isError"] is True


# ----- the four kinds -----------------------------------------------------------------------------


def test_an_observation_is_pushed_and_the_owner_takes_it(server: ms.ScoutMCP, vault: Path, inbox: Path) -> None:
    out = tool(server, "propose_observation", text="The widget ships in April now", about="widget")
    assert out["isError"] is False, out
    sc = out["structuredContent"]
    assert (sc["agent"], sc["reader"], sc["ok"]) == ("duet", "delegate:duet", True)
    assert sc["results"]["kind"] == "observation" and sc["results"]["pushed"] is True
    ulid = sc["results"]["id"]
    assert _main_files(inbox) == {f"inbox/duet/{ulid}.json"}
    assert di.pull(vault, "duet").taken == [ulid]
    copy = dp.parse(f"inbox/duet/{ulid}.json", di.copy_path(vault, "duet", ulid).read_bytes(), "duet")
    assert copy.kind == "observation" and copy.body == {"text": "The widget ships in April now", "about": "widget"}
    rows = [json.loads(line) for line in (vault / ".scout-logs" / "kb-reads.jsonl").read_text().splitlines()]
    assert (rows[-1]["command"], rows[-1]["agent"], rows[-1]["reader"]) == (
        "mcp-propose_observation",
        "duet",
        "delegate:duet",
    )


def test_a_whole_document_is_pushed_and_the_owner_takes_it(server: ms.ScoutMCP, vault: Path, inbox: Path) -> None:
    text = "# Garden plan\n\n- [ ] Order [seeds](https://example.com/seeds)\n" + "Beans grow here.\n" * 5000
    sent = {"document": "garden-plan", "title": "Garden plan", "revision": 3, "text": text}
    out = tool(server, "propose_document", **sent)
    assert out["isError"] is False and out["structuredContent"]["results"]["pushed"] is True, out
    ulid = out["structuredContent"]["results"]["id"]
    assert _main_files(inbox) == {f"inbox/duet/{ulid}.json"}
    assert di.pull(vault, "duet").taken == [ulid]
    copy = di.copy_path(vault, "duet", ulid).read_bytes()
    assert len(copy) > 4 * dp.MAX_BYTES
    assert dp.parse(f"inbox/duet/{ulid}.json", copy, "duet").body == sent
    for bad in ({**sent, "text": "see [[x]]"}, {**sent, "revision": "3"}, {**sent, "about": "x"}, {"text": "x"}):
        assert tool(server, "propose_document", **bad)["isError"] is True


def test_a_note_edit_is_checked_against_the_note_then_pushed(server: ms.ScoutMCP, vault: Path, inbox: Path) -> None:
    edits = [{"old": "Engineer at example-org", "new": "Staff engineer at example-org"}]
    out = tool(server, "propose_note_edit", path=DUETS, edits=edits, reason="promoted")
    assert out["isError"] is False, out
    ulid = out["structuredContent"]["results"]["id"]
    assert di.pull(vault, "duet").taken == [ulid]
    copy = dp.parse(f"inbox/duet/{ulid}.json", di.copy_path(vault, "duet", ulid).read_bytes(), "duet")
    assert copy.kind == "note_edit" and copy.body["edits"] == edits and copy.body["path"] == DUETS
    assert "Engineer at example-org" in (vault / DUETS).read_text(encoding="utf-8")  # nothing applied


@pytest.mark.parametrize(
    ("arguments", "kind"),
    [
        ({"path": DUETS, "edits": [{"old": "not in the note", "new": "x"}]}, "edit_doesnt_apply"),
        ({"path": DUETS, "edits": [{"old": "type: person", "new": "type: robot"}]}, "edit_doesnt_apply"),
        ({"path": DUETS, "edits": [{"old": "e", "new": "x"}]}, "edit_doesnt_apply"),  # many times
        (
            {"path": DUETS, "edits": [{"old": "Engineer", "new": "A"}, {"old": " at example-org", "new": "B"}]},
            "edit_doesnt_apply",
        ),  # two edits that touch
        ({"path": DUETS, "edits": [{"old": "Engineer at ", "new": "<"}]}, "edit_doesnt_apply"),  # makes a tag
        ({"path": PRIYA, "edits": [{"old": "Engineer at example-org", "new": "x"}]}, "edit_doesnt_apply"),  # shared
        ({"path": DUETS, "edits": ["Engineer"]}, "proposal_bad_field"),
        ({"path": DUETS, "edits": "Engineer"}, "bad_arguments"),
        ({"path": "notes/a.md", "edits": [{"old": "a", "new": "b"}]}, "proposal_bad_field"),
        ({"path": "knowledge-base/review-queue.md", "edits": [{"old": "a", "new": "b"}]}, "proposal_bad_field"),
        ({"path": DUETS, "edits": [{"old": "Engineer at example-org", "new": "x" * 5000}]}, "proposal_bad_field"),
        ({"path": DUETS, "edits": [{"old": "Engineer at example-org", "new": "<b>x</b>"}]}, "proposal_bad_field"),
        ({"path": DUETS, "edits": [{"old": "Engineer at example-org", "new": "x"}], "extra": 1}, "bad_arguments"),
    ],
)
def test_a_note_edit_that_couldnt_apply_is_refused_before_anything_is_written(
    server: ms.ScoutMCP, inbox: Path, arguments: dict[str, Any], kind: str
) -> None:
    out = tool(server, "propose_note_edit", **arguments)
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == kind, out
    assert _main_files(inbox) == set()


def test_a_note_another_agent_cant_see_is_refused(vault: Path, inbox: Path, tmp_path: Path) -> None:
    c = tmp_path / "gemini-clone"
    _run("git", "clone", "-q", str(inbox), str(c))
    srv = ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "t"), {}, inboxes={"gemini": c})
    out = tool(srv, "propose_note_edit", "gemini", path=SAM, edits=[{"old": "Contractor", "new": "Lead"}])
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "denied"
    assert "CANARY" not in json.dumps(out)


def test_a_task_update_carries_only_the_args_given(server: ms.ScoutMCP, vault: Path) -> None:
    out = tool(server, "propose_task_update", op="snooze", tag="AB12", date="2026-11-19", until="2026-11-25",
               undo=False)  # fmt: skip
    assert out["isError"] is False, out
    ulid = out["structuredContent"]["results"]["id"]
    di.pull(vault, "duet")
    copy = dp.parse(f"inbox/duet/{ulid}.json", di.copy_path(vault, "duet", ulid).read_bytes(), "duet")
    assert copy.kind == "action_item_op"
    assert copy.body == {"op": "snooze", "tag": "AB12", "date": "2026-11-19", "args": {"until": "2026-11-25"}}
    bad = tool(server, "propose_task_update", op="explode", tag="AB12", date="2026-11-19")
    assert bad["isError"] is True and bad["structuredContent"]["error"]["kind"].startswith("proposal_")


def test_a_proposal_that_cant_be_pushed_stays_committed(server: ms.ScoutMCP, inbox: Path, clone: Path) -> None:
    _run("git", "-C", str(clone), "remote", "set-url", "origin", str(inbox.parent / "gone.git"))
    out = tool(server, "propose_observation", text="A deadline moved")
    assert out["isError"] is False
    assert out["structuredContent"]["results"]["pushed"] is False
    assert "couldn't push" in out["structuredContent"]["results"]["notes"][0]
    assert _run("git", "-C", str(clone), "rev-list", "--count", "HEAD") == "1"  # committed in the clone, unpushed


def test_a_push_out_of_time_leaves_the_proposal_committed(server: ms.ScoutMCP, clone: Path) -> None:
    server.push_within = 0.0
    out = tool(server, "propose_observation", text="A deadline moved")
    assert out["isError"] is False
    results = out["structuredContent"]["results"]
    assert results["pushed"] is False and "in time" in results["notes"][0]
    assert not (clone / ".git" / "rebase-merge").exists() and not (clone / ".git" / "rebase-apply").exists()


def test_a_slow_push_doesnt_hold_up_other_calls(server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    """The push runs outside the server's lock: a read waits for no inbox."""
    import threading

    pushing, release = threading.Event(), threading.Event()

    def slow_push(clone: Path, delegate: str, *, within: float | None = None) -> tuple[bool, list[str]]:
        pushing.set()
        release.wait(10)
        return True, []

    monkeypatch.setattr(di, "push_clone", slow_push)
    server.busy_wait = 0.5
    results: list[dict[str, Any]] = []
    worker = threading.Thread(target=lambda: results.append(tool(server, "propose_observation", text="x")))
    worker.start()
    try:
        assert pushing.wait(10)
        assert tool(server, "info", "gemini")["isError"] is False  # answered while duet's push is under way
        again = tool(server, "propose_observation", text="y")  # duet's own clone is still busy
        assert again["isError"] is True and again["structuredContent"]["error"]["kind"] == "busy"
    finally:
        release.set()
        worker.join(10)
    assert results and results[0]["isError"] is False and results[0]["structuredContent"]["results"]["pushed"]


def test_a_clone_that_cant_be_written_is_a_tool_error(server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    def full_disk(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(di, "propose", full_disk)
    out = tool(server, "propose_observation", text="A deadline moved")
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "inbox_unwritable", out


def test_a_server_without_the_markdown_parser_says_so(server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    """The MCP server's own venv (never the one bootstrap doctor reads) without markdown-it-py[linkify]: a
    distinct answer naming the fix, never edit_doesnt_apply, which would send the agent hunting its own mistake."""
    from scout import delegate_markup

    monkeypatch.setattr(delegate_markup, "parser_missing", lambda: ["linkify_it"])
    edits = [{"old": "Engineer at example-org", "new": "Staff engineer at example-org"}]
    out = tool(server, "propose_note_edit", path=DUETS, edits=edits, reason="promoted")
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "server_incomplete", out
    assert out["structuredContent"]["error"]["message"] == ms.PARSER_MISSING


def _gemini(inbox: Path, vault: Path, tmp_path: Path) -> ms.ScoutMCP:
    c = tmp_path / "gemini-clone"
    _run("git", "-C", str(inbox.parent), "clone", "-q", str(inbox), str(c))
    return ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "t"), {}, inboxes={"gemini": c})


def test_an_edit_on_a_line_naming_a_hidden_note_is_refused(vault: Path, inbox: Path, tmp_path: Path) -> None:
    """gemini can't see Sam, so Ben's line that names him isn't in the part of the note it was shown: an edit to
    it would be a guess at text it never read, and would tell it that text is there."""
    srv = _gemini(inbox, vault, tmp_path)
    out = tool(srv, "propose_note_edit", "gemini", path=GEMINIS, edits=[{"old": "Pairs with", "new": "Works with"}])
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "edit_doesnt_apply", out
    assert out["structuredContent"]["error"]["message"] == ms.EDIT_DOESNT_APPLY
    assert "sam" not in json.dumps(out["structuredContent"]["error"]).lower()
    assert _main_files(inbox) == set()
    shown = tool(srv, "propose_note_edit", "gemini", path=GEMINIS, edits=[{"old": "Designer", "new": "Lead designer"}])
    assert shown["isError"] is False, shown  # a line it was shown: fine


def test_an_edit_refusal_says_nothing_about_lines_the_agent_wasnt_shown(
    vault: Path, inbox: Path, tmp_path: Path
) -> None:
    """ "example-org" is in Ben's note twice, once on a line naming Sam, which gemini isn't shown. The check
    counts only what gemini is shown, so its answer is the same whatever the hidden line holds (the owner's
    review counts the whole note, and refuses it there), and every refusal is the one same message."""
    srv = _gemini(inbox, vault, tmp_path)
    once = tool(srv, "propose_note_edit", "gemini", path=GEMINIS, edits=[{"old": "example-org", "new": "acme"}])
    assert once["isError"] is False, once
    messages = {
        tool(srv, "propose_note_edit", "gemini", path=GEMINIS, edits=edits)["structuredContent"]["error"]["message"]
        for edits in (
            [{"old": "e", "new": "x"}],  # many times in what it is shown
            [{"old": "not in the note", "new": "x"}],
            [{"old": "Pairs with", "new": "x"}],  # only on the hidden line
            [{"old": "Designer", "new": "A"}, {"old": " at", "new": "B"}],  # touching edits
        )
    }
    assert messages == {ms.EDIT_DOESNT_APPLY}


def test_a_note_edit_is_checked_against_the_commit_not_the_working_tree(server: ms.ScoutMCP, vault: Path) -> None:
    """Nothing the owner hasn't committed changes the answer: an uncommitted note is denied as a missing one
    is, and a copy of ``old`` on an uncommitted line doesn't make it appear twice."""
    new = "knowledge-base/topics/uncommitted.md"
    (vault / new).parent.mkdir(parents=True, exist_ok=True)
    (vault / new).write_text("---\nname: uncommitted\ntype: topic\n---\n\nDraft body.\n", encoding="utf-8")
    for path in (new, "knowledge-base/topics/no-such-note.md"):
        out = tool(server, "propose_note_edit", path=path, edits=[{"old": "Draft", "new": "Final"}])
        assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "denied", (path, out)
    # A note only this agent reads (#1043: a shared one takes no agent edits).
    with (vault / DUETS).open("a", encoding="utf-8") as fh:
        fh.write("Not committed: also on the widget project.\n")
    edits = [{"old": "the widget project.", "new": "the gadget project."}]
    out = tool(server, "propose_note_edit", path=DUETS, edits=edits)
    assert out["isError"] is False, out


def test_a_slow_fetch_stops_before_the_rebase(
    server: ms.ScoutMCP, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fetch that eats the push's time leaves no rebase to be killed half way (and no index.lock behind)."""
    import time

    assert tool(server, "propose_observation", text="first")["structuredContent"]["results"]["pushed"] is True
    real = di._agent_git
    steps: list[str] = []

    def slow(clone_: Path, *args: str, **kwargs: Any) -> Any:
        steps.append(args[0])
        if args[0] == "fetch":
            time.sleep(0.3)
        return real(clone_, *args, **kwargs)

    monkeypatch.setattr(di, "_agent_git", slow)
    server.push_within = 2.0  # under MIN_REBASE_S once the fetch is done
    out = tool(server, "propose_observation", text="second")["structuredContent"]["results"]
    assert out["pushed"] is False and "in time" in out["notes"][0] and "next proposal" in out["notes"][0]
    assert "fetch" in steps and "rebase" not in steps  # stopped before the rebase: nothing to kill or undo
    assert not (clone / ".git" / "index.lock").exists()
    server.push_within = 60.0
    monkeypatch.setattr(di, "_agent_git", real)
    third = tool(server, "propose_observation", text="third")["structuredContent"]["results"]
    assert third["pushed"] is True  # the next proposal carries the one left behind
    assert _run("git", "-C", str(clone), "status", "-sb").startswith("## main...origin/main")


def test_a_left_index_lock_is_reported_not_retried(server: ms.ScoutMCP, clone: Path) -> None:
    assert tool(server, "propose_observation", text="first")["structuredContent"]["results"]["pushed"] is True
    _run("git", "-C", str(clone), "commit", "-q", "--allow-empty", "--no-verify", "-m", "a proposal left behind")
    (clone / ".git" / "index.lock").write_text("")
    pushed, notes = di.push_clone(clone, "duet", within=5.0)
    assert pushed is False and any("index.lock" in n and "owner removes it" in n for n in notes)


def test_two_agents_cant_share_one_clone(vault: Path, clone: Path) -> None:
    store = ms.TokenStore.parse(TOKEN_LINES, "t")
    with pytest.raises(ms.TokenError, match="already proposes from"):
        ms.inbox_clones([f"duet={clone}", f"gemini={clone}"], {}, store, vault)


# ----- configuration -----------------------------------------------------------------------------


def test_inbox_clones_come_from_flags_or_the_environment(vault: Path, clone: Path) -> None:
    store = ms.TokenStore.parse(TOKEN_LINES, "t")
    assert ms.inbox_clones([], {ms.INBOXES_ENV: f" duet={clone} "}, store, vault) == {"duet": clone.resolve()}
    assert ms.inbox_clones([], {}, store, vault) == {}


@pytest.mark.parametrize(
    ("value", "fragment"),
    [
        ("duet", "<agent>=<clone>"),
        ("=x", "<agent>=<clone>"),
        ("Bad Agent=x", "<agent>=<clone>"),
        ("codex={clone}", "no token is for codex"),
        ("duet={vault}", "a vault or a mirror"),
        ("duet={vault}/sub", "isn't a git clone"),
    ],
)
def test_a_bad_inbox_is_refused(vault: Path, clone: Path, value: str, fragment: str) -> None:
    (vault / "sub").mkdir(exist_ok=True)
    store = ms.TokenStore.parse(TOKEN_LINES, "t")
    with pytest.raises(ms.TokenError, match=fragment.replace("<", "<").replace("(", r"\(")):
        ms.inbox_clones([value.format(vault=vault, clone=clone)], {}, store, vault)


def test_a_clone_inside_the_vault_is_refused(vault: Path, inbox: Path) -> None:
    inside = vault / "inbox-duet"
    _run("git", "clone", "-q", str(inbox), str(inside))
    with pytest.raises(ms.TokenError, match="inside"):
        ms.inbox_clones([f"duet={inside}"], {}, ms.TokenStore.parse(TOKEN_LINES, "t"), vault)


def test_mcp_serve_refuses_a_bad_inbox(vault: Path) -> None:
    result = runner.invoke(
        app, ["mcp", "serve", "--repo", str(vault), "--inbox", "duet=/nowhere"], env={ms.TOKENS_ENV: TOKEN_LINES}
    )
    assert result.exit_code == 2 and "--inbox duet" in result.output
