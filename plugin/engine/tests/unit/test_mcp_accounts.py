"""``scoutctl mcp serve --accounts``: hosted Scout, one vault per account (:mod:`scout.mcp_accounts`).

Two accounts, ``acme`` and ``bolt``, each a copy of the privacy fixture vault shaped as a delegate mirror (its
manifest names ``duet``), each with a marker note of its own and a ``duet`` token of its own. Both agents have the
same id, read as the same reader under the same policy: only the account tells their calls apart, so these tests
hold each account's marker against the other account's token, through every tool and every per-call structure the
server keeps.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import delegate_inbox as di
from scout import mcp_server as ms
from scout.cli import app
from scout.kb import agent_query as aq
from scout.kb.ontology import clear_frontmatter_cache
from scout.mcp_accounts import MIRROR_MANIFEST, AccountError, HostedAccounts, LocalAccounts
from tests.unit.privacy_vault_helpers import build_privacy_vault, commit_files, git_env

runner = CliRunner()

DELEGATES_BLOCK = """\
  delegates:
    duet:
      include_private: true
"""
ACCOUNTS = ("acme", "bolt")
TOKENS = {"acme": "scout_acme-duet-token", "bolt": "scout_bolt-duet-token"}
MARKERS = {"acme": "ACME-ONLY-7Q2X", "bolt": "BOLT-ONLY-3K9Z"}


def _marker_rel(account: str) -> str:
    return f"knowledge-base/topics/{account}-plans.md"


def _marker_text(account: str) -> str:
    return (
        f"---\nname: {account}-plans\ntype: topic\nvisibility: normal\n---\n\n# {account} plans\n\n"
        f"The shared roadmap word is quarterly. {MARKERS[account]} belongs to {account} alone.\n"
    )


def _run(*args: str) -> str:
    return subprocess.run(list(args), capture_output=True, check=True, text=True, env=git_env()).stdout.strip()


def _make_account(root: Path, account: str, *, token_lines: str | None = None) -> Path:
    folder = root / account
    folder.mkdir(parents=True)
    vault = build_privacy_vault(folder)
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    (vault / _marker_rel(account)).write_text(_marker_text(account), encoding="utf-8")
    manifest = vault / MIRROR_MANIFEST
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"delegate": "duet"}), encoding="utf-8")
    commit_files(vault, f"{account}: list duet, add its plans", "scout-config.yaml", _marker_rel(account))
    lines = token_lines if token_lines is not None else f"duet {ms.token_hash(TOKENS[account])}\n"
    (folder / "tokens").write_text(lines, encoding="utf-8")
    return vault


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("SCOUT_MODE", "SCOUT_READER", "SCOUT_INBOX_DIR", "SCOUT_DATA_DIR", ms.TOKENS_ENV, ms.INBOXES_ENV):
        monkeypatch.delenv(key, raising=False)
    clear_frontmatter_cache()
    accounts = tmp_path / "accounts"
    for account in ACCOUNTS:
        _make_account(accounts, account)
    return accounts


@pytest.fixture
def server(root: Path) -> ms.ScoutMCP:
    return ms.ScoutMCP(None, None, {}, accounts=HostedAccounts(root, {}), log=lambda _l: None)


def rpc(srv: ms.ScoutMCP, method: str, params: dict[str, Any] | None = None, *, account: str = "acme") -> ms.Response:
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return srv.handle("POST", ms.ENDPOINT, {"Authorization": f"Bearer {TOKENS[account]}"}, json.dumps(message).encode())


def tool(srv: ms.ScoutMCP, verb: str, account: str = "acme", **arguments: Any) -> dict[str, Any]:
    resp = rpc(srv, "tools/call", {"name": verb, "arguments": arguments}, account=account)
    assert resp.status == 200, resp.body
    result: dict[str, Any] = resp.body["result"]
    return result


def _text(result: dict[str, Any]) -> str:
    return json.dumps(result)


def _main_files(bare: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(bare), "ls-tree", "-r", "--name-only", "main"], capture_output=True)
    return out.stdout.decode().split() if out.returncode == 0 else []


def _other(account: str) -> str:
    return next(a for a in ACCOUNTS if a != account)


def _until(check: Any, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out waiting"
        time.sleep(0.01)


# ----- reads stay in their account ----------------------------------------------------------------------


@pytest.mark.parametrize("account", ACCOUNTS)
def test_every_read_tool_sees_only_its_own_accounts_vault(server: ms.ScoutMCP, account: str) -> None:
    mine, theirs = MARKERS[account], MARKERS[_other(account)]
    found = tool(server, "search", account, query="quarterly roadmap word", scope="all")
    assert mine in _text(found) and theirs not in _text(found)
    by_marker = tool(server, "search", account, query=theirs, scope="all")["structuredContent"]
    assert by_marker["results"] == [] and by_marker["total_matching_notes"] == 0
    got = tool(server, "get", account, ref=_marker_rel(account))
    assert got["isError"] is False and mine in _text(got)
    for result in (
        tool(server, "get", account, ref=_marker_rel(_other(account))),
        tool(server, "get", account, ref=f"{_other(account)}-plans"),
        tool(server, "list", account, folder="knowledge-base/topics"),
        tool(server, "links", account, ref=_marker_rel(_other(account))),
        tool(server, "changes", account, since="1w", limit=50),
        tool(server, "info", account),
        tool(server, "related", account, name=f"{_other(account)}-plans"),
    ):
        assert theirs not in _text(result)
        assert f"{_other(account)}-plans" not in json.dumps(result["structuredContent"].get("results"))
    listed = _text(tool(server, "list", account, folder="knowledge-base/topics"))
    assert f"{account}-plans" in listed


@pytest.mark.parametrize(
    "ref",
    [
        "../../bolt/vault/knowledge-base/topics/bolt-plans.md",
        "knowledge-base/../../../bolt/vault/knowledge-base/topics/bolt-plans.md",
        "/{root}/bolt/vault/knowledge-base/topics/bolt-plans.md",
    ],
)
def test_a_path_cant_climb_out_of_its_accounts_vault(server: ms.ScoutMCP, root: Path, ref: str) -> None:
    out = tool(server, "get", "acme", ref=ref.replace("/{root}", str(root)))
    assert MARKERS["bolt"] not in _text(out)
    for folder in ("..", "../..", "../../bolt/vault/knowledge-base", str(root / "bolt" / "vault")):
        assert MARKERS["bolt"] not in _text(tool(server, "list", "acme", folder=folder))


def test_each_account_reads_as_its_own_mirrors_delegate_not_the_processs_reader(root: Path) -> None:
    resolver = HostedAccounts(root, {"SCOUT_READER": "elsewhere", "SCOUT_DATA_DIR": "/somewhere/else"})
    for account in resolver.accounts:
        assert account.env["SCOUT_READER"] == "delegate:duet"
        assert account.env["SCOUT_DATA_DIR"] == str(root / account.id / "vault")
    srv = ms.ScoutMCP(None, None, {}, accounts=resolver)
    assert tool(srv, "info", "bolt")["structuredContent"]["reader"] == "delegate:duet"


def test_a_token_resolves_to_its_own_account_only(root: Path) -> None:
    resolver = HostedAccounts(root, {})
    for account in ACCOUNTS:
        found = resolver.resolve(f"Bearer {TOKENS[account]}", None)
        assert found is not None and found.account.id == account and found.agent == "duet"
        by_path = resolver.resolve(None, TOKENS[account])
        assert by_path is not None and by_path.account.id == account
    assert resolver.resolve("Bearer scout_nobodys-token", None) is None
    assert resolver.resolve(None, None) is None and resolver.resolve("Basic abc", None) is None


def test_a_kept_answer_never_goes_to_the_same_call_from_another_account(
    server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same agent id, tool, arguments, reader and policy in two accounts: only the account keys them apart."""
    release = threading.Event()
    runs: list[str] = []
    real = aq.related

    def slow(vault: Path, reader: str, name: str, hops: int) -> aq.QueryResult:
        runs.append(vault.parent.name)
        assert release.wait(10)
        return real(vault, reader, name, hops)

    monkeypatch.setattr(aq, "related", slow)
    lines: list[str] = []
    server.log, server.call_timeout = lines.append, 0.05
    first = tool(server, "related", "acme", name="acme-plans")
    assert first["structuredContent"]["error"]["kind"] == "timed_out"
    release.set()
    _until(lambda: any("kept for its retry" in line for line in lines))
    assert any(line.startswith("call related duet@acme") for line in lines)
    assert {k[-1] for k in server._late} == {"acme"}
    server.call_timeout = ms.CALL_TIMEOUT_S
    tool(server, "related", "bolt", name="acme-plans")
    assert runs == ["acme", "bolt"]  # bolt's call ran on bolt's vault; acme's kept answer is still acme's
    assert {k[-1] for k in server._late} == {"acme"}


def test_a_call_in_flight_isnt_joined_by_the_same_call_from_another_account(
    server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    runs: list[str] = []
    real = aq.related

    def slow(vault: Path, reader: str, name: str, hops: int) -> aq.QueryResult:
        runs.append(vault.parent.name)
        assert release.wait(10)
        return real(vault, reader, name, hops)

    monkeypatch.setattr(aq, "related", slow)
    outs: dict[str, dict[str, Any]] = {}
    threads = [
        threading.Thread(target=lambda a=a: outs.__setitem__(a, tool(server, "related", a, name="priya")), daemon=True)
        for a in ACCOUNTS
    ]
    threads[0].start()
    _until(lambda: runs)
    threads[1].start()
    _until(lambda: len(runs) == 2)  # a run of its own, not acme's
    release.set()
    for t in threads:
        t.join(5)
    assert sorted(runs) == ["acme", "bolt"]
    assert server._running == {}


def test_each_accounts_audit_log_is_in_its_own_vault(server: ms.ScoutMCP, root: Path) -> None:
    tool(server, "search", "acme", query="quarterly")
    acme_log = root / "acme" / "vault" / ".scout-logs" / "kb-reads.jsonl"
    bolt_log = root / "bolt" / "vault" / ".scout-logs" / "kb-reads.jsonl"
    assert acme_log.is_file() and "mcp-search" in acme_log.read_text(encoding="utf-8")
    assert not bolt_log.exists() or "mcp-search" not in bolt_log.read_text(encoding="utf-8")


# ----- what refuses to start ------------------------------------------------------------------------------


def test_a_token_listed_under_two_accounts_refuses_to_start(tmp_path: Path) -> None:
    accounts = tmp_path / "accounts"
    _make_account(accounts, "acme")
    _make_account(accounts, "bolt", token_lines=f"duet {ms.token_hash(TOKENS['acme'])}\n")
    with pytest.raises(AccountError, match="belongs to one account"):
        HostedAccounts(accounts, {})


def test_two_accounts_on_one_vault_refuse_to_start(tmp_path: Path) -> None:
    accounts = tmp_path / "accounts"
    _make_account(accounts, "acme")
    (accounts / "bolt").mkdir()
    (accounts / "bolt" / "vault").symlink_to(accounts / "acme" / "vault")
    (accounts / "bolt" / "tokens").write_text(f"duet {ms.token_hash(TOKENS['bolt'])}\n", encoding="utf-8")
    with pytest.raises(AccountError, match="share a folder"):
        HostedAccounts(accounts, {})


def test_a_vault_that_isnt_a_mirror_refuses_to_start(tmp_path: Path) -> None:
    accounts = tmp_path / "accounts"
    vault = _make_account(accounts, "acme")
    (vault / MIRROR_MANIFEST).unlink()
    with pytest.raises(AccountError, match="isn't a delegate mirror"):
        HostedAccounts(accounts, {})


@pytest.mark.parametrize(
    ("setup", "fragment"),
    [
        (lambda r: (r / "Not_An_Id").mkdir(), "its id"),
        (lambda r: (r / "empty").mkdir(), "no vault"),
        (lambda r: (r / "acme" / "tokens").write_text("", encoding="utf-8"), "lists no tokens"),
        (lambda r: (r / "acme" / "inboxes" / "gemini").mkdir(parents=True), "no token of this account is for"),
    ],
)
def test_an_account_folder_that_cant_be_served_safely_refuses_to_start(
    tmp_path: Path, setup: Any, fragment: str
) -> None:
    accounts = tmp_path / "accounts"
    _make_account(accounts, "acme")
    setup(accounts)
    with pytest.raises(AccountError, match=fragment):
        HostedAccounts(accounts, {})


def test_an_empty_accounts_folder_refuses_to_start(tmp_path: Path) -> None:
    with pytest.raises(AccountError, match="holds no accounts"):
        HostedAccounts(tmp_path, {})
    with pytest.raises(AccountError, match="can't read"):
        HostedAccounts(tmp_path / "missing", {})


def test_a_vault_swapped_under_a_running_server_is_refused(server: ms.ScoutMCP, root: Path) -> None:
    assert tool(server, "info", "acme")["isError"] is False
    vault = root / "acme" / "vault"
    vault.rename(root / "acme" / "vault-was")
    vault.symlink_to(root / "bolt" / "vault")  # acme's vault now names bolt's folder
    resp = rpc(server, "tools/call", {"name": "search", "arguments": {"query": "quarterly"}}, account="acme")
    assert resp.status == 503 and MARKERS["bolt"] not in json.dumps(resp.body)
    assert tool(server, "info", "bolt")["isError"] is False  # bolt is unaffected


def test_scoutmcp_takes_a_vault_or_accounts_never_both(root: Path) -> None:
    store = ms.TokenStore.parse(f"duet {ms.token_hash('x')}", "t")
    with pytest.raises(ValueError, match="not both"):
        ms.ScoutMCP(root / "acme" / "vault", store, {}, accounts=HostedAccounts(root, {}))
    with pytest.raises(ValueError, match="a vault and tokens"):
        ms.ScoutMCP(None, None, {})
    local = ms.ScoutMCP(root / "acme" / "vault", store, {})
    assert isinstance(local.accounts, LocalAccounts) and local.accounts.account.id == "local"


# ----- proposals stay in their account ----------------------------------------------------------------------


@pytest.fixture
def proposing(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Path]]:
    """acme's duet has an inbox clone; bolt's duet (the same agent id) has none."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for key, value in git_env().items():
        if key.startswith("GIT_"):
            monkeypatch.setenv(key, value)
    monkeypatch.setenv(di.ALLOW_LOCAL_ENV, "1")  # a local bare inbox: tests only
    bare = tmp_path / "acme-duet-inbox.git"
    _run("git", "init", "-q", "--bare", "-b", "main", str(bare))
    clone = root / "acme" / "inboxes" / "duet"
    clone.parent.mkdir(parents=True)
    _run("git", "clone", "-q", str(bare), str(clone))
    yield {"bare": bare, "clone": clone}


def test_only_the_account_whose_agent_has_an_inbox_may_propose(root: Path, proposing: dict[str, Path]) -> None:
    srv = ms.ScoutMCP(None, None, dict(os.environ), accounts=HostedAccounts(root, dict(os.environ)))
    acme = [t["name"] for t in rpc(srv, "tools/list", account="acme").body["result"]["tools"]]
    bolt = [t["name"] for t in rpc(srv, "tools/list", account="bolt").body["result"]["tools"]]
    assert "propose_observation" in acme and not any(n.startswith("propose") for n in bolt)
    refused = rpc(srv, "tools/call", {"name": "propose_observation", "arguments": {"text": "x"}}, account="bolt")
    assert refused.body["error"]["code"] == ms.INVALID_PARAMS

    out = tool(srv, "propose_observation", "acme", text="acme's duet noticed something", about="acme-plans")
    assert out["isError"] is False, out
    files = _main_files(proposing["bare"])
    assert any(f.startswith("inbox/duet/") for f in files)
    acme_log = (root / "acme" / "vault" / ".scout-logs" / "kb-reads.jsonl").read_text(encoding="utf-8")
    assert "mcp-propose_observation" in acme_log
    bolt_log = root / "bolt" / "vault" / ".scout-logs" / "kb-reads.jsonl"
    assert not bolt_log.exists() or "mcp-propose" not in bolt_log.read_text(encoding="utf-8")


def test_a_note_edit_is_judged_against_its_own_accounts_vault(root: Path, proposing: dict[str, Path]) -> None:
    srv = ms.ScoutMCP(None, None, dict(os.environ), accounts=HostedAccounts(root, dict(os.environ)))
    edit = {"old": f"{MARKERS['bolt']} belongs to bolt alone.", "new": "now acme's"}
    out = tool(srv, "propose_note_edit", "acme", path=_marker_rel("bolt"), edits=[edit])
    assert out["isError"] is True and MARKERS["bolt"] not in json.dumps(out["structuredContent"].get("results"))
    assert not any(f.startswith("inbox/") for f in _main_files(proposing["bare"]))  # nothing was proposed


def test_an_accounts_inbox_clone_inside_another_accounts_vault_refuses_to_start(
    root: Path, proposing: dict[str, Path]
) -> None:
    inside = root / "bolt" / "vault" / "acme-inbox"
    proposing["clone"].rename(inside)
    proposing["clone"].symlink_to(inside)
    with pytest.raises(AccountError):
        HostedAccounts(root, dict(os.environ))


# ----- the command ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("extra", [["--repo", "."], ["--tokens", "t"], ["--inbox", "duet=x"]])
def test_mcp_serve_accounts_refuses_a_single_vaults_options(tmp_path: Path, extra: list[str]) -> None:
    result = runner.invoke(app, ["mcp", "serve", "--accounts", str(tmp_path), *extra])
    assert result.exit_code == 2 and "--accounts" in result.output


def test_mcp_serve_accounts_says_why_a_folder_cant_be_served(tmp_path: Path) -> None:
    result = runner.invoke(app, ["mcp", "serve", "--accounts", str(tmp_path)])
    assert result.exit_code == 2 and "holds no accounts" in result.output
