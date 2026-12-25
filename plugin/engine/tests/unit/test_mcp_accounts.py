"""``scoutctl mcp serve --accounts``: one server, one vault per account, and no way from one to another.

Three made-up delegate mirrors of ``duet`` (``alpha``, ``bravo``, ``charlie``) whose notes exist and carry a canary
word unique to their vault. Their configs are byte-identical and every token is ``duet``'s (``alpha`` and ``bravo``
have two each, ``duet`` and ``laptop``), so the same call from the same agent reads as the same reader under the
same policy in every account: only the account can tell their answers apart. ``alpha`` also holds symlinks into
``bravo`` (a note, a folder, and a note ``bravo`` has under the name ``alpha`` links to), and every vault links to
names only another vault has.

Every test holds each answer to two rules (:func:`owned_by`): no other vault's canary anywhere in it, and every
note path in it is a real file of the caller's own vault, reached through no symlink. Design:
``docs/superpowers/specs/2026-12-17-mcp-vault-per-account-design.md``.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from scout import delegate_inbox as di
from scout import delegate_mirror as dm
from scout import mcp_accounts as ma
from scout import mcp_server as ms
from scout.cli import app, delegate_write_refusal
from scout.kb import agent_query as aq
from scout.kb.ontology import clear_frontmatter_cache
from tests.unit.privacy_vault_helpers import NO_AUTO_MAINTENANCE, git, git_env

runner = CliRunner()

# One config for every vault: the policy fingerprint in a call's key is then the same for all of them.
CONFIG = """\
user:
  name: Alex
privacy:
  delegates:
    duet:
      include_private: true
"""


@dataclass(frozen=True)
class Spec:
    canary: str
    project: str
    person: str
    stranger: str  # another vault's project: linked here, never resolved here
    stranger_person: str  # another vault's person: a relationship here, never resolved here


SPECS = {
    "alpha": Spec("ALPHA-CANARY-7731", "lighthouse", "priya", "harbor", "sam"),
    "bravo": Spec("BRAVO-CANARY-4402", "harbor", "sam", "lighthouse", "priya"),
    "charlie": Spec("CHARLIE-CANARY-9055", "orchard", "alex", "harbor", "sam"),
}
# Every account is a mirror of delegate:duet, so every token is duet's. A token is named by its key: alpha and bravo
# have two (two clients of one agent), charlie one.
AGENT = "duet"
KEYS = {"alpha": ("duet", "laptop"), "bravo": ("duet", "laptop"), "charlie": ("laptop",)}
GRANTS = [(account, key) for account, keys in KEYS.items() for key in keys]
# Names of alpha's symlinks into bravo: never listed, searched or read.
LINKS = ("bravo-pricing", "bravo-kb")
# Keys whose value is the client's own words, echoed back: never checked as a path.
ECHOES = frozenset({"ref", "query", "folder", "since", "message"})


def token(account: str, key: str) -> str:
    return f"scout_{account}-{key}-token"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def mirror(vault: Path, delegate: str = AGENT) -> None:
    """Make ``vault`` a delegate mirror clone: the manifest ``scoutctl delegate sync`` writes."""
    doc = {"schema_version": 1, "generator": "scoutctl delegate sync", "delegate": delegate, "files": 3}
    _write(vault / dm.MANIFEST_PATH, json.dumps(doc) + "\n")


def _commit(vault: Path, subject: str) -> None:
    git(vault, *NO_AUTO_MAINTENANCE, "add", "-A")
    git(vault, *NO_AUTO_MAINTENANCE, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", subject)


def build_vault(root: Path, account: str) -> Path:
    s = SPECS[account]
    vault = root / account
    _write(vault / "scout-config.yaml", CONFIG)
    mirror(vault)
    _write(
        vault / f"knowledge-base/projects/{s.project}/{s.project}.md",
        f"---\nname: {s.project}\ntype: project\nstatus: active\ndelegate_scope: [duet]\n---\n\n"
        f"# {s.project.title()}\n\nThe {s.project} rollout, tracked as {s.canary}.\n"
        f"Led by [[{s.person}]]; see also [[{s.stranger}]].\n",
    )
    _write(
        vault / f"knowledge-base/people/{s.person}.md",
        f"---\nname: {s.person}\ntype: person\nrelationships:\n"
        f'  - type: works_on\n    target: "[[{s.project}]]"\n'
        f'  - type: works_with\n    target: "[[{s.stranger_person}]]"\n---\n\n'
        f"# {s.person.title()}\n\nWorks on [[{s.project}]] ({s.canary}), with [[{s.stranger_person}]].\n",
    )
    _write(
        vault / "knowledge-base/topics/pricing.md",
        f"---\nname: pricing\ntype: topic\n---\n\n# Pricing\n\nPricing rollout notes for {s.project}: {s.canary}.\n",
    )
    git(vault, "init", "-q", "-b", "main")
    git(vault, "config", "core.symlinks", "false")
    _commit(vault, f"seed {account}")
    return vault


def link_into(alpha: Path, bravo: Path) -> None:
    """alpha's symlinks into bravo: a note, a folder, and the note bravo has under a name alpha links to."""
    (alpha / "knowledge-base/topics/bravo-pricing.md").symlink_to(bravo / "knowledge-base/topics/pricing.md")
    (alpha / "knowledge-base/bravo-kb").symlink_to(bravo / "knowledge-base", target_is_directory=True)
    (alpha / "knowledge-base/people/sam.md").symlink_to(bravo / "knowledge-base/people/sam.md")
    _commit(alpha, "link into bravo")


def make_clone(root: Path, name: str) -> Path:
    bare = root / f"{name}.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True, env=git_env())
    clone = root / "inboxes" / name
    clone.parent.mkdir(exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True, env=git_env(), capture_output=True)
    return clone


def accounts_doc(vaults: dict[str, Path], inboxes: dict[str, dict[str, Path]] | None = None) -> dict[str, Any]:
    accounts = []
    for account, vault in vaults.items():
        entry: dict[str, Any] = {
            "id": account,
            "vault": str(vault),
            "tokens": [{"agent": AGENT, "sha256": ms.token_hash(token(account, k))} for k in KEYS[account]],
        }
        if inboxes and account in inboxes:
            entry["inboxes"] = {a: str(p) for a, p in inboxes[account].items()}
        accounts.append(entry)
    return {"schema_version": 1, "accounts": accounts}


def write_accounts(path: Path, doc: dict[str, Any] | str) -> None:
    """Replace the file as an operator should: a new file renamed over the old one."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class World:
    root: Path
    vaults: dict[str, Path]
    file: Path
    clone: Path
    server: ms.ScoutMCP


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> World:
    root = tmp_path_factory.mktemp("accounts").resolve()
    vaults = {account: build_vault(root, account) for account in SPECS}
    link_into(vaults["alpha"], vaults["bravo"])
    clone = make_clone(root, "alpha-duet")
    file = root / "accounts.yaml"
    write_accounts(file, accounts_doc(vaults, {"alpha": {"duet": clone}}))
    grants = ma.AccountsFile(file, {})
    return World(root, vaults, file, clone, ms.ScoutMCP(None, None, {}, grants=grants, log=lambda _l: None))


@pytest.fixture(autouse=True)
def _cold() -> None:
    clear_frontmatter_cache()


def rpc(
    srv: ms.ScoutMCP,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    tok: str | None,
    path: str = ms.ENDPOINT,
    headers: dict[str, str] | None = None,
) -> ms.Response:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    h = {**({"Authorization": f"Bearer {tok}"} if tok is not None else {}), **(headers or {})}
    return srv.handle("POST", path, h, json.dumps(message).encode())


def tool(srv: ms.ScoutMCP, account: str, key: str, verb: str, **arguments: Any) -> dict[str, Any]:
    resp = rpc(srv, "tools/call", {"name": verb, "arguments": arguments}, tok=token(account, key))
    assert resp.status == 200, resp.body
    result: dict[str, Any] = resp.body["result"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    structured: dict[str, Any] = result["structuredContent"]
    return structured


def _strings(value: Any, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v, str(k))
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v, key)
    elif isinstance(value, str):
        yield key, value


def _without_echoes(value: Any) -> Any:
    """``value`` without what echoes the client's own words (``query`` is an object, with the words in it)."""
    if isinstance(value, dict):
        return {k: _without_echoes(v) for k, v in value.items() if k not in ECHOES - {"message"}}
    if isinstance(value, list):
        return [_without_echoes(v) for v in value]
    return value


def owned_by(answer: Any, account: str, vaults: dict[str, Path]) -> None:
    """No other vault's canary anywhere in ``answer``; every note path in it a file of ``account``'s own vault,
    reached through no symlink; none of alpha's links into bravo named outside an echo of the client's words."""
    text = json.dumps(_without_echoes(answer))  # an error message is checked: the canaries are never asked for
    for other, spec in SPECS.items():
        if other != account:
            assert spec.canary not in text, f"{other}'s note reached {account}: {text[:400]}"
    own = vaults[account].resolve()
    for key, value in _strings(answer):
        if key in ECHOES:
            continue
        assert not any(name in value for name in LINKS), f"a link into bravo showed in {key}: {value}"
        for rel in re.findall(r"(?:knowledge-base|meetings|action-items)/[\w./-]*\.md", value):
            assert (own / rel).is_file() and (own / rel).resolve() == own / rel, f"{account} was shown {rel}"


def probes(world: World, account: str) -> Iterator[tuple[str, dict[str, Any]]]:
    me = SPECS[account]
    yield "info", {}
    yield "search", {"query": "pricing rollout", "scope": "all"}
    yield "search", {"query": "rollout", "limit": 50}
    yield "get", {"ref": "pricing"}
    yield "get", {"ref": "knowledge-base/topics/pricing.md"}
    yield "links", {"ref": "pricing"}
    yield "links", {"ref": me.project}
    yield "links", {"ref": me.person}
    yield "related", {"name": me.person, "hops": 3}
    yield "related", {"name": me.project, "hops": 3}
    for folder in ("", "knowledge-base", "knowledge-base/topics", "knowledge-base/people", "knowledge-base/bravo-kb"):
        yield "list", {"folder": folder}
    yield "changes", {"since": "30d", "limit": 200}
    # alpha's symlinks into bravo, by path and by the name bravo's note has
    yield "get", {"ref": "knowledge-base/topics/bravo-pricing.md"}
    yield "get", {"ref": "knowledge-base/bravo-kb/topics/pricing.md"}
    yield "get", {"ref": "knowledge-base/people/sam.md"}
    for other in (o for o in SPECS if o != account):
        s = SPECS[other]
        theirs = world.vaults[other]
        yield "search", {"query": s.canary, "scope": "all"}
        yield "search", {"query": s.project}
        yield "get", {"ref": s.project}
        yield "get", {"ref": s.person}
        yield "get", {"ref": f"knowledge-base/projects/{s.project}/{s.project}.md"}
        yield "get", {"ref": str(theirs / "knowledge-base/topics/pricing.md")}
        yield "get", {"ref": f"../{other}/knowledge-base/topics/pricing.md"}
        yield "links", {"ref": s.project}
        yield "related", {"name": s.person, "hops": 3}
        yield "list", {"folder": f"../{other}"}


@pytest.mark.parametrize(("account", "key"), GRANTS)
def test_every_tool_reads_only_its_own_accounts_vault(world: World, account: str, key: str) -> None:
    shown: dict[tuple[str, str], dict[str, Any]] = {}
    for verb, args in probes(world, account):
        answer = tool(world.server, account, key, verb, **args)
        owned_by(answer, account, world.vaults)
        shown[(verb, json.dumps(args, sort_keys=True))] = answer
    me = SPECS[account]
    # The vault isn't empty, and the tools found its notes: an empty answer would prove nothing.
    assert me.canary in json.dumps(shown[("get", json.dumps({"ref": "pricing"}))])
    assert me.canary in json.dumps(shown[("search", json.dumps({"query": "pricing rollout", "scope": "all"}))])
    assert shown[("info", "{}")]["ok"] is True
    links = shown[("links", json.dumps({"ref": me.project}))]["results"]
    assert me.stranger in links["unresolved"]  # another vault's project: never resolved here
    assert [row["path"] for row in links["links_to"]] == [f"knowledge-base/people/{me.person}.md"]
    for other in (o for o in SPECS if o != account):
        s = SPECS[other]
        assert shown[("get", json.dumps({"ref": s.project}))]["ok"] is False
        assert shown[("get", json.dumps({"ref": s.person}))]["ok"] is False  # alpha's sam.md is a link into bravo
        assert shown[("search", json.dumps({"query": s.canary, "scope": "all"}, sort_keys=True))]["results"] == []


def test_a_path_outside_the_vault_is_refused_the_same_whether_its_note_exists(world: World) -> None:
    there = world.vaults["bravo"] / "knowledge-base/topics/pricing.md"
    nowhere = world.vaults["bravo"] / "knowledge-base/topics/no-such-note.md"
    a = tool(world.server, "alpha", "laptop", "get", ref=str(there))
    b = tool(world.server, "alpha", "laptop", "get", ref=str(nowhere))
    assert a["error"]["kind"] == b["error"]["kind"] == "bad_path"
    assert a["error"]["message"].replace(str(there), "X") == b["error"]["message"].replace(str(nowhere), "X")


def test_each_account_sees_its_own_note_at_a_path_every_vault_has(world: World) -> None:
    for account in SPECS:
        got = tool(world.server, account, "laptop", "get", ref="knowledge-base/topics/pricing.md")
        assert SPECS[account].canary in got["results"]["body"]
        owned_by(got, account, world.vaults)


# ----- caches: one agent name, two accounts ---------------------------------------------------------------------


def _until(check: Callable[[], Any], timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def test_the_same_call_from_two_accounts_runs_twice_and_each_gets_its_own(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    srv = ms.ScoutMCP(None, None, {}, grants=world.server.grants, log=lambda _l: None)
    release, runs = threading.Event(), []
    real = aq.search

    def held(vault: Path, *args: Any, **kw: Any) -> aq.QueryResult:
        runs.append(vault)
        release.wait(10)
        return real(vault, *args, **kw)

    monkeypatch.setattr(aq, "search", held)
    out: dict[str, dict[str, Any]] = {}
    threads = [
        threading.Thread(target=lambda a=a: out.__setitem__(a, tool(srv, a, "laptop", "search", query="pricing")))
        for a in ("alpha", "bravo")
    ]
    for t in threads:
        t.start()
    _until(lambda: len(runs) == 2)  # two runs in flight at once: neither waits on the other's future
    release.set()
    for t in threads:
        t.join(10)
    assert sorted(runs) == sorted([world.vaults["alpha"], world.vaults["bravo"]])
    for account in ("alpha", "bravo"):
        assert SPECS[account].canary in json.dumps(out[account])
        owned_by(out[account], account, world.vaults)


def test_an_answer_kept_for_one_accounts_retry_never_goes_to_another(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines: list[str] = []
    srv = ms.ScoutMCP(None, None, {}, grants=world.server.grants, log=lines.append)
    release, runs = threading.Event(), []
    real = aq.search

    def held(vault: Path, *args: Any, **kw: Any) -> aq.QueryResult:
        runs.append(vault)
        release.wait(10)
        return real(vault, *args, **kw)

    monkeypatch.setattr(aq, "search", held)
    srv.call_timeout = 0.05
    first = tool(srv, "alpha", "laptop", "search", query="pricing")
    assert first["error"]["kind"] == "timed_out"
    release.set()
    _until(lambda: any("kept for its retry" in line for line in lines))
    assert any(line.startswith("call search alpha/duet") for line in lines)
    srv.call_timeout = ms.CALL_TIMEOUT_S
    bravo = tool(srv, "bravo", "laptop", "search", query="pricing")
    assert SPECS["bravo"].canary in json.dumps(bravo)
    owned_by(bravo, "bravo", world.vaults)
    alpha = tool(srv, "alpha", "laptop", "search", query="pricing")  # the kept answer, for its own retry
    assert SPECS["alpha"].canary in json.dumps(alpha)
    assert runs == [world.vaults["alpha"], world.vaults["bravo"]]
    assert any("call search alpha/duet: the answer kept" in line for line in lines)


# ----- concurrent requests, and tokens swapped between requests ---------------------------------------------------


@pytest.fixture
def http_server(world: World) -> Iterator[tuple[str, int]]:
    httpd = ms.make_server(world.server, "127.0.0.1", 0, log=lambda _l: None)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield "127.0.0.1", int(httpd.server_address[1])
    finally:
        httpd.shutdown()
        httpd.server_close()


def _post(conn: http.client.HTTPConnection, tok: str, method: str, params: dict[str, Any], path: str = ms.ENDPOINT,
          headers: dict[str, str] | None = None) -> dict[str, Any]:  # fmt: skip
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    conn.request("POST", path, body, {"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                                      **(headers or {})})  # fmt: skip
    resp = conn.getresponse()
    data = resp.read()
    assert resp.status == 200, data
    out: dict[str, Any] = json.loads(data)
    return out


def test_requests_from_three_accounts_at_once_each_read_their_own_vault(
    world: World, http_server: tuple[str, int]
) -> None:
    host, port = http_server
    calls = [
        (account, key, verb, args)
        for account, key in GRANTS
        for verb, args in (
            ("search", {"query": "pricing rollout"}),
            ("get", {"ref": "pricing"}),
            ("links", {"ref": "pricing"}),
            ("related", {"name": SPECS[account].person}),
            ("list", {"folder": "knowledge-base/topics"}),
            ("info", {}),
        )
    ] * 3

    def one(call: tuple[str, str, str, dict[str, Any]]) -> None:
        account, key, verb, args = call
        conn = http.client.HTTPConnection(host, port, timeout=60)
        try:
            out = _post(conn, token(account, key), "tools/call", {"name": verb, "arguments": args})
        finally:
            conn.close()
        answer = out["result"]["structuredContent"]
        assert answer["agent"] == AGENT
        owned_by(answer, account, world.vaults)
        if verb in ("search", "get"):
            assert SPECS[account].canary in json.dumps(answer)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(one, calls))


def test_a_token_swapped_mid_session_reads_only_its_own_vault(world: World, http_server: tuple[str, int]) -> None:
    host, port = http_server
    conn = http.client.HTTPConnection(host, port, timeout=60)  # one keep-alive connection for every request
    try:
        steps = [("alpha", "duet"), ("bravo", "duet"), ("alpha", "duet"), ("charlie", "laptop"), ("bravo", "duet")]
        for account, key in steps:
            init = _post(conn, token(account, key), "initialize", {"protocolVersion": ms.PROTOCOL_VERSIONS[0]})
            assert ("propose" in init["result"]["instructions"]) is (account == "alpha")  # alpha's duet alone has one
            got = _post(conn, token(account, key), "tools/call", {"name": "get", "arguments": {"ref": "pricing"}})
            answer = got["result"]["structuredContent"]
            assert SPECS[account].canary in answer["results"]["body"]
            owned_by(answer, account, world.vaults)
        # A path token wins over a bearer header, whatever account the header's token is for: one token, one vault.
        got = _post(
            conn,
            token("bravo", "laptop"),
            "tools/call",
            {"name": "get", "arguments": {"ref": "pricing"}},
            path=f"{ms.ENDPOINT}/{token('alpha', 'laptop')}",
        )
        owned_by(got["result"]["structuredContent"], "alpha", world.vaults)
        assert SPECS["alpha"].canary in json.dumps(got)
    finally:
        conn.close()


def test_the_propose_tools_follow_the_token_not_the_agents_name(world: World) -> None:
    alpha = [t["name"] for t in rpc(world.server, "tools/list", tok=token("alpha", "duet")).body["result"]["tools"]]
    bravo = [t["name"] for t in rpc(world.server, "tools/list", tok=token("bravo", "duet")).body["result"]["tools"]]
    assert "propose_observation" in alpha and not any(n.startswith("propose") for n in bravo)
    refused = rpc(
        world.server, "tools/call", {"name": "propose_observation", "arguments": {"text": "x"}},
        tok=token("bravo", "duet"),
    ).body  # fmt: skip
    assert refused["error"]["code"] == ms.INVALID_PARAMS


# ----- unknown, expired, revoked, missing -----------------------------------------------------------------------


@pytest.fixture
def small(world: World, tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """An accounts file of its own (alpha and bravo), for tests that edit it."""
    vaults = {a: world.vaults[a] for a in ("alpha", "bravo")}
    doc = accounts_doc(vaults)
    file = tmp_path / "accounts.yaml"
    write_accounts(file, doc)
    return file, doc


def test_unknown_expired_revoked_and_missing_tokens_all_get_one_answer(small: tuple[Path, dict[str, Any]]) -> None:
    file, doc = small
    alpha = doc["accounts"][0]["tokens"]
    alpha.append({"agent": AGENT, "sha256": ms.token_hash("scout_old"), "expires": "2026-01-01T00:00:00Z"})
    alpha.append({"agent": AGENT, "sha256": ms.token_hash("scout_gone"), "revoked": True})
    write_accounts(file, doc)
    lines: list[str] = []
    srv = ms.ScoutMCP(None, None, {}, grants=ma.AccountsFile(file, {}), log=lines.append)
    answers = [
        rpc(srv, "ping", tok=None),
        rpc(srv, "ping", tok="scout_nobody"),
        rpc(srv, "ping", tok="scout_old"),
        rpc(srv, "ping", tok="scout_gone"),
        rpc(srv, "ping", tok=None, headers={"Authorization": f"Basic {token('alpha', 'duet')}"}),
        rpc(srv, "ping", tok=None, path=f"{ms.ENDPOINT}/scout_old"),
    ]
    assert {(r.status, json.dumps(r.body), r.headers) for r in answers} == {
        (401, json.dumps(answers[0].body), (("WWW-Authenticate", 'Bearer realm="scout"'),))
    }
    assert lines == [
        "auth refused: expired token (alpha/duet)",
        "auth refused: revoked token (alpha/duet)",
        "auth refused: expired token (alpha/duet)",
    ]
    assert rpc(srv, "ping", tok=token("alpha", "duet")).status == 200


def test_a_token_stops_working_at_its_expiry_without_a_reload(small: tuple[Path, dict[str, Any]]) -> None:
    file, doc = small
    doc["accounts"][1]["tokens"][1]["expires"] = "2027-01-01T00:00:00+00:00"  # bravo's laptop
    write_accounts(file, doc)
    now = [1798761599.0]  # one second before
    store = ma.AccountsFile(file, {}, clock=lambda: now[0])
    assert store.authenticate(token("bravo", "laptop")).grant is not None
    now[0] += 1
    lookup = store.authenticate(token("bravo", "laptop"))
    assert (lookup.grant, lookup.refused, lookup.account, lookup.agent) == (None, "expired", "bravo", AGENT)
    assert store.authenticate(token("bravo", "duet")).grant is not None  # only that token


def test_an_edit_to_the_accounts_file_applies_to_the_next_request(
    world: World, small: tuple[Path, dict[str, Any]]
) -> None:
    file, doc = small
    lines: list[str] = []
    srv = ms.ScoutMCP(None, None, {}, grants=ma.AccountsFile(file, {}, log=lines.append), log=lines.append)
    assert SPECS["alpha"].canary in json.dumps(tool(srv, "alpha", "laptop", "get", ref="pricing"))

    doc["accounts"][0]["tokens"][1]["revoked"] = True  # alpha's laptop
    write_accounts(file, doc)
    assert rpc(srv, "ping", tok=token("alpha", "laptop")).status == 401
    assert rpc(srv, "ping", tok=token("alpha", "duet")).status == 200
    assert "accounts reloaded: 2 accounts" in lines and "auth refused: revoked token (alpha/duet)" in lines

    del doc["accounts"][0]  # the account is gone: its tokens are unknown
    write_accounts(file, doc)
    assert rpc(srv, "ping", tok=token("alpha", "duet")).status == 401
    assert rpc(srv, "ping", tok=token("bravo", "duet")).status == 200

    doc["accounts"][0]["vault"] = str(world.vaults["charlie"])  # bravo's vault moved: its tokens follow
    write_accounts(file, doc)
    moved = tool(srv, "bravo", "laptop", "get", ref="pricing")
    assert SPECS["charlie"].canary in json.dumps(moved) and SPECS["bravo"].canary not in json.dumps(moved)

    write_accounts(file, "accounts: [")  # half written: every request is refused until it loads again
    for tok in (token("bravo", "duet"), "scout_nobody", None):
        resp = rpc(srv, "ping", tok=tok)
        assert resp.status == 503 and resp.body["error"]["message"] == "Scout can't check tokens right now"
    assert any(line.startswith("accounts file no longer loads") for line in lines)
    assert srv.grants.grants() == []
    file.unlink()
    assert rpc(srv, "ping", tok=token("bravo", "duet")).status == 503
    write_accounts(file, doc)
    assert rpc(srv, "ping", tok=token("bravo", "duet")).status == 200


def test_a_reload_without_a_log_still_applies(small: tuple[Path, dict[str, Any]]) -> None:
    file, doc = small
    store = ma.AccountsFile(file, {})
    doc["accounts"][0]["tokens"] = []
    write_accounts(file, doc)
    assert store.authenticate(token("alpha", "duet")).refused == "unknown"
    write_accounts(file, "schema_version: 2")
    assert store.authenticate(token("bravo", "duet")).refused == "unavailable"


# ----- loading the file -----------------------------------------------------------------------------------------


@pytest.fixture
def plain(tmp_path: Path) -> dict[str, Path]:
    """Mirrors of duet with a config and a manifest only: enough for the loader's checks. ``whole`` is a vault with
    no manifest (an owner's whole vault), ``other`` a mirror built for another delegate."""
    out = {}
    for name in ("one", "two", "whole", "other"):
        _write(tmp_path / name / "scout-config.yaml", CONFIG)
        out[name] = tmp_path / name
    for name in ("one", "two"):
        mirror(out[name])
    mirror(out["other"], "codex")
    (tmp_path / "loose").mkdir()
    out["loose"] = tmp_path / "loose"
    nested = tmp_path / "one" / "inner"
    _write(nested / "scout-config.yaml", CONFIG)
    mirror(nested)
    out["nested"] = nested
    for name in ("nested", "one", "two", "other", "whole"):  # a mirror's manifest is the one its HEAD commits
        git(out[name], "init", "-q", "-b", "main")
        git(out[name], "config", "core.symlinks", "false")
        _commit(out[name], "mirror")
    (tmp_path / "alias").symlink_to(tmp_path / "one", target_is_directory=True)
    out["alias"] = tmp_path / "alias"
    return out


def _doc(plain: dict[str, Path]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "accounts": [
            {"id": "one", "vault": str(plain["one"]), "tokens": [{"agent": "duet", "sha256": "a" * 64}]},
            {"id": "two", "vault": str(plain["two"]), "tokens": [{"agent": "duet", "sha256": "b" * 64}]},
        ],
    }


def _bad_cases(plain: dict[str, Path], clone: Path, inside: Path) -> list[tuple[Callable[[dict[str, Any]], Any], str]]:
    def acct(d: dict[str, Any]) -> dict[str, Any]:
        first: dict[str, Any] = d["accounts"][0]
        return first

    def tok(d: dict[str, Any]) -> dict[str, Any]:
        first: dict[str, Any] = d["accounts"][0]["tokens"][0]
        return first

    return [
        (lambda d: d.update(extra=1), "expected `schema_version` and `accounts` only"),
        (lambda d: d.update(schema_version=2), "schema_version must be 1"),
        (lambda d: d.update(accounts=[]), "lists no accounts"),
        (lambda d: d["accounts"].append("x"), "expected a mapping"),
        (lambda d: acct(d).update(owner="x"), "unknown owner"),
        (lambda d: acct(d).update(id="One!"), "id must be"),
        (lambda d: d["accounts"][1].update(id="one"), "listed twice"),
        (lambda d: acct(d).update(vault="relative/vault"), "absolute path"),
        (lambda d: acct(d).update(vault=str(plain["one"] / "missing")), "no folder"),
        (lambda d: acct(d).update(vault=str(plain["loose"])), "isn't a Scout vault"),
        (lambda d: acct(d).update(vault=str(plain["whole"])), "isn't a delegate mirror"),
        (lambda d: acct(d).update(vault=str(plain["other"])), "this account's vault is codex's mirror"),
        (lambda d: d["accounts"][1].update(vault=str(plain["one"])), "same folder or nest"),
        (lambda d: d["accounts"][1].update(vault=str(plain["nested"])), "same folder or nest"),
        (lambda d: d["accounts"][1].update(vault=str(plain["alias"])), "same folder or nest"),
        (lambda d: acct(d).update(tokens="x"), "tokens must be a list"),
        (lambda d: acct(d).update(tokens=["x"]), "expected a mapping"),
        (lambda d: tok(d).update(scope="all"), "unknown scope"),
        (lambda d: tok(d).update(agent="Duet Bot"), "agent must be"),
        (lambda d: tok(d).update(sha256="abc"), "64 lower-case hex"),
        (lambda d: tok(d).update(sha256="A" * 64), "64 lower-case hex"),
        (lambda d: d["accounts"][1]["tokens"][0].update(sha256="a" * 64), "listed twice in the file"),
        (lambda d: tok(d).update(revoked="yes"), "revoked must be true or false"),
        (lambda d: tok(d).update(expires="2027-01-01T00:00:00"), "no time zone"),
        (lambda d: tok(d).update(expires="next week"), "isn't an ISO 8601 time"),
        (lambda d: tok(d).update(expires=5), "must be an ISO 8601 time"),
        (lambda d: acct(d).update(reader="agent:group:ops"), "unknown reader"),  # a mirror is its delegate's view
        (lambda d: acct(d).update(inboxes=["duet"]), "inboxes must map"),
        (lambda d: acct(d).update(inboxes={"codex": str(clone)}), "has no token in this account"),
        (lambda d: acct(d).update(inboxes={"duet": "inboxes/duet"}), "inbox must be an absolute path"),
        (lambda d: acct(d).update(inboxes={"duet": str(plain["loose"])}), "isn't a git clone"),
        (
            lambda d: (
                acct(d).update(inboxes={"duet": str(clone)}),
                d["accounts"][1].update(inboxes={"duet": str(clone)}),
            ),
            "give each its own",
        ),  # fmt: skip
        (lambda d: acct(d).update(inboxes={"duet": str(inside)}), "inside one another"),
    ]


def test_a_bad_accounts_file_is_refused(plain: dict[str, Path], tmp_path: Path) -> None:
    clone = make_clone(tmp_path, "duet")
    inside = plain["two"] / "inbox"  # a clone inside another account's vault
    subprocess.run(["git", "init", "-q", str(inside)], check=True, env=git_env())
    ma.parse_accounts(yaml.safe_dump(_doc(plain)), "f", {})  # the base loads
    for mutate, fragment in _bad_cases(plain, clone, inside):
        doc = _doc(plain)
        mutate(doc)
        with pytest.raises(ma.AccountsError, match=re.escape(fragment)):
            ma.parse_accounts(yaml.safe_dump(doc), "f", {})
    with pytest.raises(ma.AccountsError, match="isn't YAML"):
        ma.parse_accounts("accounts: [", "f", {})
    for manifest, fragment in (
        ("[1, 2]", "isn't a delegate mirror's manifest"),
        ('{"generator": "something else", "delegate": "duet"}', "isn't a delegate mirror's manifest"),
        ('{"generator": "scoutctl delegate sync", "delegate": "Duet Bot"}', "names no valid delegate"),
        ("{not json", "isn't a delegate mirror's manifest"),
    ):
        _write(plain["two"] / dm.MANIFEST_PATH, manifest)
        git(plain["two"], "add", dm.MANIFEST_PATH)  # only it: the clone inside two has no commit to add
        git(plain["two"], "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "manifest")
        with pytest.raises(ma.AccountsError, match=re.escape(fragment)):
            ma.parse_accounts(yaml.safe_dump(_doc(plain)), "f", {})
    with pytest.raises(ma.AccountsError, match="can't read"):
        ma.AccountsFile(tmp_path / "missing.yaml", {})


def test_a_good_accounts_file_maps_each_token_to_one_grant(plain: dict[str, Path], tmp_path: Path) -> None:
    clone = make_clone(tmp_path, "duet")
    text = (
        "schema_version: 1\naccounts:\n"
        f"  - id: one\n    vault: {plain['one']}\n    inboxes:\n      duet: {clone}\n"
        f"    tokens:\n      - agent: duet\n        sha256: {ms.token_hash('t1')}\n"
        "        expires: 2999-01-01T00:00:00Z\n"  # YAML reads it as a timestamp
        f"  - id: two\n    vault: {plain['two']}\n    tokens: []\n"
    )
    # The server's own vault, reader and inbox never reach an account: it reads its mirror as the mirror's delegate.
    server_env = {"PATH": "/usr/bin", "SCOUT_READER": "owner", "SCOUT_DATA_DIR": "/srv/own", "SCOUT_INBOX_DIR": "/x"}
    accounts = ma.parse_accounts(text, "f", server_env)
    (grant,) = accounts.by_agent.values()
    assert (grant.account, grant.agent, grant.vault) == ("one", "duet", plain["one"].resolve())
    assert grant.inbox == clone.resolve()
    assert grant.env == {
        "PATH": "/usr/bin",
        "SCOUT_DATA_DIR": str(plain["one"].resolve()),
        "SCOUT_READER": "delegate:duet",
    }
    assert grant.who == "one/duet" and accounts.accounts == ("one", "two")
    assert accounts.lookup("t1", 0.0).grant == grant and accounts.lookup("t2", 0.0).refused == "unknown"


def test_only_the_manifest_head_commits_makes_a_mirror(plain: dict[str, Path]) -> None:
    text = yaml.safe_dump(_doc(plain))
    manifest = plain["one"] / dm.MANIFEST_PATH
    committed = manifest.read_text(encoding="utf-8")
    manifest.write_text(committed.replace('"duet"', '"codex"'), encoding="utf-8")  # edited, not committed
    with pytest.raises(ma.AccountsError, match="isn't the one HEAD commits"):
        ma.parse_accounts(text, "f", {})
    manifest.unlink()  # deleted, not committed
    with pytest.raises(ma.AccountsError, match="isn't the one HEAD commits"):
        ma.parse_accounts(text, "f", {})
    manifest.write_text(committed, encoding="utf-8")
    ma.parse_accounts(text, "f", {})
    git(plain["one"], "rm", "-q", "--cached", dm.MANIFEST_PATH)  # in the tree, but HEAD no longer commits it
    git(plain["one"], "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "untrack the manifest")
    with pytest.raises(ma.AccountsError, match="HEAD commits no"):
        ma.parse_accounts(text, "f", {})


def test_check_accounts_refuses_a_clone_that_checks_out_links(plain: dict[str, Path], tmp_path: Path) -> None:
    file = tmp_path / "accounts.yaml"
    write_accounts(file, _doc(plain))
    assert runner.invoke(app, ["mcp", "check-accounts", str(file)]).exit_code == 0
    git(plain["two"], "config", "--unset", "core.symlinks")
    result = runner.invoke(app, ["mcp", "check-accounts", str(file)])
    assert result.exit_code == 2 and "account two: git may check out links in its vault" in result.stderr


def test_a_whole_vault_is_never_served_even_with_no_reader_set(world: World, tmp_path: Path) -> None:
    whole = tmp_path / "whole"
    _write(whole / "scout-config.yaml", CONFIG)
    git(whole, "init", "-q", "-b", "main")
    _commit(whole, "a whole vault")
    doc = {"schema_version": 1, "accounts": [{"id": "x", "vault": str(whole), "tokens": []}]}
    file = tmp_path / "accounts.yaml"
    write_accounts(file, doc)
    with pytest.raises(ma.AccountsError, match="isn't a delegate mirror"):
        ma.AccountsFile(file, {})  # the server's env has no SCOUT_READER: it would have read as the owner
    result = runner.invoke(app, ["mcp", "check-accounts", str(file)])
    assert result.exit_code == 2 and "never a whole vault" in result.stderr


def test_single_vault_mode_is_one_grant_store_among_others(world: World) -> None:
    store = ms.TokenStore.parse(f"duet {ms.token_hash('t')}", "x")
    grants = ma.SingleVaultGrants(world.vaults["alpha"], store, {"A": "1"})
    assert grants.authenticate(None).refused == "missing"
    assert grants.authenticate("nope").refused == "unknown"
    found = grants.authenticate("t").grant
    assert found is not None and (found.account, found.who, found.env, found.inbox) == ("", "duet", {"A": "1"}, None)
    assert grants.grants() == [found]
    with pytest.raises(ValueError, match="needs a vault"):
        ms.ScoutMCP(None, None, {})
    assert ma.accounts_path(None, {}) is None
    assert ma.accounts_path(None, {ma.ACCOUNTS_ENV: " /x.yaml "}) == Path("/x.yaml")


# ----- proposals ------------------------------------------------------------------------------------------------


def test_a_proposal_goes_only_to_its_own_accounts_inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for key, value in git_env().items():
        if key.startswith("GIT_"):
            monkeypatch.setenv(key, value)
    for key in ("SCOUT_MODE", "SCOUT_READER", "SCOUT_INBOX_DIR", "SCOUT_DATA_DIR", ms.INBOXES_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(di.ALLOW_LOCAL_ENV, "1")  # a local bare inbox: tests only
    root = tmp_path.resolve()
    vaults = {a: build_vault(root, a) for a in ("alpha", "bravo")}
    bares, clones = {}, {}
    for account in vaults:
        clones[account] = make_clone(root, f"{account}-duet")
        bares[account] = root / f"{account}-duet.git"
        dm.save_links(
            vaults[account],
            {"duet": dm.DelegateLink(id="duet", remote=str(root / f"{account}-mirror.git"),
                                     linked_at="2026-11-19T00:00:00Z", account_unshared=True)},
        )  # fmt: skip
        di.link(vaults[account], "duet", str(bares[account]))
    file = root / "accounts.yaml"
    write_accounts(file, accounts_doc(vaults, {a: {"duet": clones[a]} for a in vaults}))
    srv = ms.ScoutMCP(None, None, {}, grants=ma.AccountsFile(file, dict(os.environ)), log=lambda _l: None)

    def main_files(bare: Path) -> set[str]:
        out = subprocess.run(["git", "-C", str(bare), "ls-tree", "-r", "--name-only", "main"], capture_output=True)
        return set(out.stdout.decode().split()) if out.returncode == 0 else set()

    seen = tool(srv, "alpha", "duet", "propose_observation", text="The lighthouse rollout moved a week.")
    assert seen["ok"] is True and seen["results"]["pushed"] is True
    assert len(main_files(bares["alpha"])) == 1 and main_files(bares["bravo"]) == set()

    a = SPECS["alpha"]
    edit = tool(
        srv, "alpha", "duet", "propose_note_edit",
        path=f"knowledge-base/projects/{a.project}/{a.project}.md",
        edits=[{"old": f"The {a.project} rollout", "new": f"The {a.project} launch"}],
    )  # fmt: skip
    assert edit["ok"] is True, edit
    b = SPECS["bravo"]
    for path, old in (
        (f"knowledge-base/projects/{b.project}/{b.project}.md", f"The {b.project} rollout"),  # only bravo has it
        ("knowledge-base/topics/pricing.md", f"Pricing rollout notes for {b.project}"),  # bravo's text, alpha's path
        (str(vaults["bravo"] / f"knowledge-base/projects/{b.project}/{b.project}.md"), f"The {b.project} rollout"),
    ):
        refused = tool(srv, "alpha", "duet", "propose_note_edit", path=path, edits=[{"old": old, "new": "x"}])
        assert refused["ok"] is False
        owned_by(refused, "alpha", vaults)
    assert len(main_files(bares["alpha"])) == 2 and main_files(bares["bravo"]) == set()

    theirs = tool(srv, "bravo", "duet", "propose_observation", text="The harbor migration slipped.")
    assert theirs["ok"] is True and len(main_files(bares["bravo"])) == 1 and len(main_files(bares["alpha"])) == 2


def test_one_accounts_stuck_proposal_never_makes_anothers_wait(world: World) -> None:
    srv = ms.ScoutMCP(None, None, {}, grants=world.server.grants, log=lambda _l: None)
    srv.busy_wait = 0.05
    with srv._proposal_lock("alpha"):  # alpha's proposal is still pushing
        with srv._turn("bravo"):  # bravo's goes ahead at once
            pass
        with pytest.raises(ms._Busy), srv._turn("alpha"):  # alpha's next one waits for alpha's
            pass
    with srv._turn("alpha"):
        pass
    assert srv._proposal_lock("alpha") is not srv._proposal_lock("bravo")


# ----- the state folders and the file's owner -------------------------------------------------------------------


def _relink(vault: Path, rel: str, target: Path) -> None:
    """Make ``vault/rel`` a symlink to ``target`` (``target`` made first), setting aside what was there."""
    here = vault / rel
    target.mkdir(parents=True, exist_ok=True)
    if here.is_dir() and not here.is_symlink():
        here.rename(here.with_name(here.name + ".aside"))
    here.parent.mkdir(parents=True, exist_ok=True)
    here.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("rel", [".scout-logs", ".scout-cache", ".scout-state", ".scout-cache/relate"])
def test_a_state_folder_that_is_a_symlink_is_refused_at_load(tmp_path: Path, rel: str) -> None:
    root = tmp_path.resolve()
    vaults = {a: build_vault(root, a) for a in ("alpha", "bravo")}
    _relink(vaults["alpha"], rel, vaults["bravo"] / rel)
    with pytest.raises(ma.AccountsError, match=re.escape(f"{rel} is a symlink")):
        ma.parse_accounts(yaml.safe_dump(accounts_doc(vaults)), "f", {})


def test_a_state_folder_must_be_a_folder(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    vaults = {a: build_vault(root, a) for a in ("alpha", "bravo")}
    _write(vaults["alpha"] / ".scout-logs", "not a folder\n")
    with pytest.raises(ma.AccountsError, match=r"\.scout-logs is not a folder"):
        ma.parse_accounts(yaml.safe_dump(accounts_doc(vaults)), "f", {})
    assert ma.state_problem(vaults["bravo"]) is None


def test_a_state_folder_link_after_load_refuses_only_that_account(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    vaults = {a: build_vault(root, a) for a in ("alpha", "bravo")}
    file = root / "accounts.yaml"
    write_accounts(file, accounts_doc(vaults))
    lines: list[str] = []
    srv = ms.ScoutMCP(None, None, {}, grants=ma.AccountsFile(file, {}, log=lines.append), log=lambda _l: None)
    for account in vaults:  # both write their own read logs
        assert tool(srv, account, "duet", "get", ref="pricing")["ok"] is True
    theirs = vaults["bravo"] / ".scout-logs" / "kb-reads.jsonl"
    before = theirs.read_bytes()

    _relink(vaults["alpha"], ".scout-logs", vaults["bravo"] / ".scout-logs")
    for _ in range(2):
        resp = rpc(srv, "tools/call", {"name": "get", "arguments": {"ref": "pricing"}}, tok=token("alpha", "duet"))
        assert resp.status == 503 and resp.body["error"]["message"] == "this account can't be served right now"
    assert theirs.read_bytes() == before  # nothing of alpha's
    assert tool(srv, "bravo", "duet", "get", ref="pricing")["ok"] is True  # every other account is served
    refused = [line for line in lines if line.startswith("account alpha is refused")]
    assert refused == ["account alpha is refused until its vault is fixed: .scout-logs is a symlink"]  # once

    (vaults["alpha"] / ".scout-logs").unlink()
    assert tool(srv, "alpha", "duet", "get", ref="pricing")["ok"] is True
    assert "account alpha is served again" in lines


def test_a_pull_that_brings_a_link_or_another_mirror_refuses_the_account(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    vaults = {a: build_vault(root, a) for a in ("alpha", "bravo")}
    (vaults["alpha"] / ".scout-cache" / "relate").mkdir(parents=True)  # a plain folder at load
    file = root / "accounts.yaml"
    write_accounts(file, accounts_doc(vaults))
    store = ma.AccountsFile(file, {})
    assert store.authenticate(token("alpha", "duet")).grant is not None

    deep = vaults["alpha"] / ".scout-cache" / "relate" / "store"
    deep.symlink_to(vaults["bravo"], target_is_directory=True)  # two folders down: only a commit tells
    git(vaults["alpha"], "add", "-f", ".scout-cache/relate/store")
    git(vaults["alpha"], "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "pull")
    lookup = store.authenticate(token("alpha", "duet"))
    assert (lookup.grant, lookup.refused, lookup.account) == (None, "unsafe", "alpha")
    assert lookup.reason == ".scout-cache/relate/store is a symlink"
    assert store.authenticate(token("bravo", "duet")).grant is not None

    git(vaults["alpha"], "rm", "-q", "--cached", ".scout-cache/relate/store")
    deep.unlink()
    mirror(vaults["alpha"], "codex")  # the pull made it another delegate's mirror
    _commit(vaults["alpha"], "now codex's")
    lookup = store.authenticate(token("alpha", "duet"))
    assert lookup.refused == "unsafe" and lookup.reason == "its vault is now codex's mirror, not duet's"

    git(vaults["alpha"], "rm", "-q", dm.MANIFEST_PATH)  # and then no mirror at all
    git(vaults["alpha"], "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "no mirror")
    lookup = store.authenticate(token("alpha", "duet"))
    assert lookup.refused == "unsafe" and "HEAD commits no" in lookup.reason


def test_a_refusal_is_checked_again_on_the_next_request(tmp_path: Path) -> None:
    """A fast-forward pull writes the tree and index before it moves the branch ref: a request in between sees a
    manifest HEAD doesn't commit yet, and must not keep that refusal once the ref moves (which no key sees)."""
    root = tmp_path.resolve()
    vaults = {a: build_vault(root, a) for a in ("alpha", "bravo")}
    alpha = vaults["alpha"]
    file = root / "accounts.yaml"
    write_accounts(file, accounts_doc(vaults))
    store = ma.AccountsFile(file, {})
    assert store.authenticate(token("alpha", "duet")).grant is not None
    doc = json.loads((alpha / dm.MANIFEST_PATH).read_text(encoding="utf-8"))
    _write(alpha / dm.MANIFEST_PATH, json.dumps({**doc, "files": 4}) + "\n")
    git(alpha, "add", dm.MANIFEST_PATH)  # the tree and the index: the pull's first half
    tree = git(alpha, "write-tree").strip()
    commit = git(alpha, "commit-tree", tree, "-p", "HEAD", "-m", "pull").strip()
    lookup = store.authenticate(token("alpha", "duet"))
    assert lookup.refused == "unsafe" and lookup.reason.endswith("isn't the one HEAD commits")
    git(alpha, "update-ref", "refs/heads/main", commit)  # the second half: only the branch ref moves
    assert store.authenticate(token("alpha", "duet")).grant is not None


def test_a_vault_must_be_a_clone_of_its_own(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    vaults = {a: build_vault(root, a) for a in ("alpha", "bravo")}
    text = yaml.safe_dump(accounts_doc(vaults))
    alpha = vaults["alpha"]
    real = root / "alpha.git-dir"
    (alpha / ".git").rename(real)
    (alpha / ".git").write_text(f"gitdir: {real}\n", encoding="utf-8")  # a separate git dir: still a repository
    assert git(alpha, "rev-parse", "HEAD").strip()
    with pytest.raises(ma.AccountsError, match=re.escape("isn't a clone of its own (.git isn't a folder")):
        ma.parse_accounts(text, "f", {})
    (alpha / ".git").unlink()  # no repository: git would find the one above it
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "alpha/scout-config.yaml", f"alpha/{dm.MANIFEST_PATH}")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "a repository above")
    with pytest.raises(ma.AccountsError, match=re.escape("isn't a clone of its own")):
        ma.parse_accounts(text, "f", {})


def test_a_symlinked_accounts_file_in_a_folder_others_may_write_is_refused(
    small: tuple[Path, dict[str, Any]], tmp_path: Path
) -> None:
    file, _doc = small
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    try:
        link = shared / "accounts.yaml"
        link.symlink_to(file)
        assert ma.file_problem(file) is None  # the file itself, in its own folder, is fine
        with pytest.raises(ma.AccountsError, match="its folder .*shared is writable"):
            ma.AccountsFile(link, {})
    finally:
        shared.chmod(0o700)


def test_a_state_folder_that_cant_be_read_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "v"
    shut = vault / ".scout-cache" / "shut"
    shut.mkdir(parents=True)
    shut.chmod(0)
    try:
        assert ma.state_problem(vault) == ".scout-cache/shut can't be checked (Permission denied)"
    finally:
        shut.chmod(0o700)

    def refuse(path: Any, *a: Any, **kw: Any) -> os.stat_result:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "lstat", refuse)
    assert ma.state_problem(vault) == ".scout-logs can't be checked (Permission denied)"


def test_a_link_in_an_inbox_clone_refuses_the_proposal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for key, value in git_env().items():
        if key.startswith("GIT_"):
            monkeypatch.setenv(key, value)
    root = tmp_path.resolve()
    vaults = {a: build_vault(root, a) for a in ("alpha", "bravo")}
    clone = make_clone(root, "alpha-duet")
    (clone / "inbox").symlink_to(vaults["bravo"], target_is_directory=True)
    file = root / "accounts.yaml"
    write_accounts(file, accounts_doc(vaults, {"alpha": {"duet": clone}}))
    srv = ms.ScoutMCP(None, None, {}, grants=ma.AccountsFile(file, {}), log=lambda _l: None)
    refused = tool(srv, "alpha", "duet", "propose_observation", text="The lighthouse rollout moved a week.")
    assert refused["ok"] is False and refused["error"]["kind"] == "inbox_folder_unsafe", refused
    assert not (vaults["bravo"] / "duet").exists()  # nothing written through the link


def test_an_accounts_file_someone_else_may_write_is_refused(
    small: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    file, doc = small
    file.chmod(0o664)
    with pytest.raises(ma.AccountsError, match="writable by its group or everyone"):
        ma.AccountsFile(file, {})
    result = runner.invoke(app, ["mcp", "check-accounts", str(file)])
    assert result.exit_code == 0 and "warning: the accounts file" in result.stderr, result.output
    file.chmod(0o644)
    folder = file.parent
    folder.chmod(0o777)
    try:
        with pytest.raises(ma.AccountsError, match="its folder .* is writable"):
            ma.AccountsFile(file, {})
    finally:
        folder.chmod(0o700)
    store = ma.AccountsFile(file, {})
    file.chmod(0o666)  # on a reload too: every request is refused until it is fixed
    write_accounts(file, doc)
    file.chmod(0o666)
    assert store.authenticate(token("alpha", "duet")).refused == "unavailable"
    file.chmod(0o600)
    assert store.authenticate(token("alpha", "duet")).grant is not None
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(file).st_uid + 1 or 1)
    assert "belongs to uid" in (ma.file_problem(file) or "")
    assert ma.file_problem(file.parent / "missing.yaml") is None


def test_a_broken_file_is_logged_once_not_per_request(small: tuple[Path, dict[str, Any]]) -> None:
    file, _doc = small
    lines: list[str] = []
    srv = ms.ScoutMCP(None, None, {}, grants=ma.AccountsFile(file, {}, log=lines.append), log=lines.append)
    write_accounts(file, "accounts: [")
    for _ in range(3):
        assert rpc(srv, "ping", tok=token("alpha", "duet")).status == 503
    assert len([line for line in lines if "no longer loads" in line]) == 1
    assert not [line for line in lines if line.startswith("auth refused")]


# Files that don't load: how to write each one (from the doc, or from the text), and what the server and the check say.
_Edit = Callable[[dict[str, Any]], Any]


def _bravo(**changes: Any) -> _Edit:
    return lambda doc: doc["accounts"][1].update(changes)


def _bravos_token(changes: dict[Any, Any]) -> _Edit:
    return lambda doc: doc["accounts"][1]["tokens"][0].update(changes)


DONT_LOAD: dict[str, tuple[_Edit, Callable[[str], str | bytes], str]] = {
    "a day that doesn't exist": (
        _bravos_token({"expires": "@day"}),
        lambda t: t.replace("'@day'", "2026-02-30T00:00:00Z"),
        "doesn't exist",
    ),
    "a name read as a date": (_bravo(id="@id"), lambda t: t.replace("'@id'", "2026-13-45"), "doesn't exist"),
    "not UTF-8": (_bravo(), lambda t: t.encode() + b"# caf\xe9\n", "isn't UTF-8"),
    "a number for a key": (_bravo(odd=1, **{"@key": 1}), lambda t: t.replace("'@key'", "5"), "unknown 5, odd"),
    "a number for a token's key": (_bravos_token({5: 1, "odd": 1}), str, "unknown 5, odd"),
    "deep nesting": (_bravo(), lambda t: t + "deep: " + "[" * 5000, "nested too deeply"),
    "a NUL in a vault's path": (_bravo(vault="/srv/a\0b"), str, "vault must be an absolute path"),
    "a NUL in an inbox's path": (_bravo(inboxes={"duet": "/srv/a\0b"}), str, "inbox must be an absolute path"),
}


def write_one_that_doesnt_load(file: Path, doc: dict[str, Any], how: str) -> str:
    """Replace ``file`` with ``doc`` made not to load. What the server and the check should say about it."""
    change, edit, why = DONT_LOAD[how]
    doc = yaml.safe_load(yaml.safe_dump(doc))
    before = yaml.safe_dump(doc, sort_keys=False)
    change(doc)
    out = edit(yaml.safe_dump(doc, sort_keys=False))
    assert out != before
    tmp = file.with_suffix(".tmp")
    tmp.write_bytes(out if isinstance(out, bytes) else out.encode())
    os.replace(tmp, file)
    return why


@pytest.mark.parametrize("first", ["a call with a token", "a call without one"])
@pytest.mark.parametrize("how", DONT_LOAD)
def test_a_file_that_doesnt_load_answers_503_until_it_loads(
    small: tuple[Path, dict[str, Any]], how: str, first: str
) -> None:
    file, doc = small
    lines: list[str] = []
    srv = ms.ScoutMCP(None, None, {}, grants=ma.AccountsFile(file, {}, log=lines.append), log=lines.append)
    httpd = ms.make_server(srv, "127.0.0.1", 0, log=lines.append)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def status(method: str, path: str, tok: str | None = None) -> int:
        conn = http.client.HTTPConnection("127.0.0.1", int(httpd.server_address[1]), timeout=60)
        try:
            ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) if method == "POST" else None
            conn.request(method, path, ping, {"Authorization": f"Bearer {tok}"} if tok else {})
            return conn.getresponse().status
        finally:
            conn.close()

    good = [token("alpha", "duet"), token("bravo", "duet")]
    try:
        assert [status("POST", ms.ENDPOINT, t) for t in good] == [200, 200]
        why = write_one_that_doesnt_load(file, doc, how)
        calls = [*good, None, *good] if first == "a call with a token" else [None, *good, None]
        assert {status("POST", ms.ENDPOINT, t) for t in calls} == {503}
        assert status("GET", ms.HEALTH) == 200
        said = [line for line in lines if "no longer loads" in line]
        assert len(said) == 1 and why in said[0]
        write_accounts(file, doc)
        assert [status("POST", ms.ENDPOINT, t) for t in good] == [200, 200]
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("how", DONT_LOAD)
def test_check_accounts_says_what_is_wrong(small: tuple[Path, dict[str, Any]], how: str) -> None:
    file, doc = small
    why = write_one_that_doesnt_load(file, doc, how)
    result = runner.invoke(app, ["mcp", "check-accounts", str(file)])
    assert result.exit_code == 2 and why in result.stderr and "internal error" not in result.output


@pytest.mark.parametrize("problem", [ma.AccountsError("not now"), MemoryError()])
def test_a_file_that_doesnt_load_is_tried_again_every_ten_seconds(
    small: tuple[Path, dict[str, Any]], problem: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    file, doc = small
    now, lines, loads = [50.0], [], []  # type: ignore[var-annotated]
    real = ma.parse_accounts
    store = ma.AccountsFile(file, {}, log=lines.append, ticks=lambda: now[0])

    def fails(*_a: Any) -> ma.Accounts:
        loads.append(now[0])
        raise problem

    def ask(times: int) -> set[str | None]:
        return {store.authenticate(token("alpha", "duet")).refused for _ in range(times)}

    monkeypatch.setattr(ma, "parse_accounts", fails)
    write_accounts(file, doc)
    assert ask(50) == {"unavailable"} and loads == [50.0]
    now[0] += ma.RETRY_S - 0.5
    assert ask(50) == {"unavailable"} and loads == [50.0]
    now[0] += 0.5
    assert ask(50) == {"unavailable"} and loads == [50.0, 60.0]
    assert len(lines) == 1 and "no longer loads" in lines[0]
    monkeypatch.setattr(ma, "parse_accounts", real)
    assert ask(1) == {"unavailable"}
    now[0] += ma.RETRY_S  # the file is the same one, and now it loads
    assert ask(2) == {None}


def test_a_reload_reports_only_what_it_adds(world: World, small: tuple[Path, dict[str, Any]]) -> None:
    file, doc = small
    heard: list[list[str]] = []
    store = ma.AccountsFile(file, {}, on_new=lambda grants: heard.append([g.who for g in grants]))
    store.grants()
    assert heard == []  # nothing new: the startup report covered it
    doc["accounts"].append(accounts_doc({"charlie": world.vaults["charlie"]})["accounts"][0])
    write_accounts(file, doc)
    store.grants()
    assert heard == [["charlie/duet"]]
    doc["accounts"][0]["tokens"].pop()  # alpha keeps one token: nothing new
    write_accounts(file, doc)
    store.grants()
    assert heard == [["charlie/duet"]]


def test_mcp_serve_reports_accounts_a_reload_adds(
    small: tuple[Path, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    from scout import cli

    file, _doc = small
    cli._mcp_new_grants(ma.AccountsFile(file, {}).grants()[:1])
    said = capsys.readouterr().err
    assert "scoutctl mcp serve: alpha/duet reads as delegate:duet" in said
    assert "scoutctl mcp serve: alpha: engine" in said


# ----- the CLI --------------------------------------------------------------------------------------------------


def test_mcp_serve_with_accounts_reports_each_token_then_serves(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[ms.ScoutMCP] = []

    class FakeServer:
        server_address = ("127.0.0.1", 9999)

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            pass

    def fake_make(app_: ms.ScoutMCP, host: str, port: int, log: Any = None) -> FakeServer:
        seen.append(app_)
        return FakeServer()

    monkeypatch.setattr(ms, "make_server", fake_make)
    monkeypatch.delenv(ms.TOKENS_ENV, raising=False)
    monkeypatch.delenv(ms.INBOXES_ENV, raising=False)
    result = runner.invoke(app, ["mcp", "serve", "--accounts", str(world.file)], env={"HOME": str(world.root)})
    assert result.exit_code == 0, result.output
    assert "alpha/duet reads as delegate:duet" in result.stderr
    assert "alpha/duet reads as delegate:duet, private notes included; proposes to its inbox from" in result.stderr
    assert "charlie/duet reads as delegate:duet" in result.stderr
    assert "3 account vaults on http://127.0.0.1:9999/mcp" in result.stderr
    assert "alpha: engine" in result.stderr and "bravo: engine" in result.stderr
    assert not list((world.root / ".local/state/scout").glob("mcp-server-*.json"))  # no status file for the doctor
    assert seen and isinstance(seen[0].grants, ma.AccountsFile)

    env = {"HOME": str(world.root), ma.ACCOUNTS_ENV: str(world.file)}
    result = runner.invoke(app, ["mcp", "serve"], env=env)
    assert result.exit_code == 0 and "3 account vaults" in result.stderr


def test_mcp_serve_with_accounts_takes_no_single_vault_options(world: World, tmp_path: Path) -> None:
    for extra, env in (
        (["--tokens", str(tmp_path / "t")], {}),
        (["--repo", str(world.vaults["alpha"])], {}),
        (["--inbox", "duet=/x"], {}),
        ([], {ms.TOKENS_ENV: "duet " + "a" * 64}),
    ):
        result = runner.invoke(app, ["mcp", "serve", "--accounts", str(world.file), *extra], env=env)
        assert result.exit_code == 2 and "takes no" in result.stderr, result.output
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 1\naccounts: []\n", encoding="utf-8")
    result = runner.invoke(app, ["mcp", "serve", "--accounts", str(bad)], env={})
    assert result.exit_code == 2 and "lists no accounts" in result.stderr


def test_mcp_check_accounts_says_what_each_token_reads(world: World, tmp_path: Path) -> None:
    result = runner.invoke(app, ["mcp", "check-accounts", str(world.file)])
    assert result.exit_code == 0, result.output
    assert "3 accounts with tokens, 3 agents" in result.stdout
    assert "bravo/duet (" in result.stdout and "reads as delegate:duet" in result.stdout
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 1\n", encoding="utf-8")
    result = runner.invoke(app, ["mcp", "check-accounts", str(bad)])
    assert result.exit_code == 2 and "lists no accounts" in result.stderr
    # a hosted server's container is a delegate checkout: checking its accounts file there is allowed
    assert delegate_write_refusal(["mcp", "check-accounts", "x"], {"SCOUT_READER": "delegate:duet"}) is None
