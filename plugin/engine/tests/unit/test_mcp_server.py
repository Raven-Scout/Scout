"""``scoutctl mcp serve``: the query verbs as a remote MCP server (streamable HTTP, JSON responses).

Built on the privacy fixture vault, like ``test_cli_query.py``: every private file carries a
``CANARY-PRIV-<n>`` token that must never reach an agent that may not see it. Who is asking comes from
the token alone, so these tests hold the canaries against each token, not against a claimed name.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import mcp_server as ms
from scout.cli import app, delegate_write_refusal
from scout.kb import agent_query as aq
from scout.kb.ontology import clear_frontmatter_cache
from tests.unit.privacy_vault_helpers import CANARIES, build_privacy_vault, commit_files

runner = CliRunner()

PRIYA = "knowledge-base/people/priya.md"
SAM = "knowledge-base/people/sam.md"

DELEGATES_BLOCK = """\
  delegates:
    gemini: {}
    duet:
      include_private: true
"""

TOKENS = {"duet": "scout_duet-token", "gemini": "scout_gemini-token", "stranger": "scout_stranger-token"}
TOKEN_LINES = "\n".join(f"{agent} {ms.token_hash(tok)}" for agent, tok in TOKENS.items())


@pytest.fixture(scope="module")
def shared_vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    vault = build_privacy_vault(tmp_path_factory.mktemp("mcp"))
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    commit_files(vault, "list the delegates")
    return vault


@pytest.fixture
def vault(shared_vault: Path) -> Path:
    clear_frontmatter_cache()
    return shared_vault


@pytest.fixture
def server(vault: Path) -> ms.ScoutMCP:
    return ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "test"), {})


def rpc(
    srv: ms.ScoutMCP,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    agent: str = "duet",
    headers: dict[str, str] | None = None,
    path: str = ms.ENDPOINT,
    msg_id: Any = 1,
) -> ms.Response:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        message["id"] = msg_id
    if params is not None:
        message["params"] = params
    h = {"Authorization": f"Bearer {TOKENS[agent]}", **(headers or {})}
    return srv.handle("POST", path, h, json.dumps(message).encode())


def tool(srv: ms.ScoutMCP, verb: str, agent: str = "duet", **arguments: Any) -> dict[str, Any]:
    resp = rpc(srv, "tools/call", {"name": verb, "arguments": arguments}, agent=agent)
    assert resp.status == 200, resp.body
    result: dict[str, Any] = resp.body["result"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result


def no_canaries(text: str, *, except_for: tuple[str, ...] = ()) -> None:
    for rel, canary in CANARIES.items():
        if rel not in except_for:
            assert canary not in text, f"{rel} leaked"


# ----- tokens ---------------------------------------------------------------------------


def test_a_token_store_finds_the_agent_by_hash() -> None:
    store = ms.TokenStore.parse(f"# comment\nDuet {ms.token_hash('a')}  # phone\n\n, duet {ms.token_hash('b')}", "x")
    assert store.agent_for("a") == "duet" and store.agent_for("b") == "duet"
    assert store.agent_for("c") is None and store.agent_for("") is None and store.agent_for(None) is None
    assert store.agents == ["duet"]


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("", "lists no tokens"),
        ("duet", "expected"),
        (f"Duet Codex {'a' * 64}", "expected"),
        (f"duet cli {'a' * 64}", "expected"),
        (f"-duet {'a' * 64}", "isn't an agent id"),
        ("duet abc", "64 hex"),
        (f"duet {'g' * 64}", "64 hex"),
        (f"duet {'a' * 64}\ncodex {'A' * 64}", "listed twice"),
    ],
)
def test_a_bad_token_store_is_refused(text: str, fragment: str) -> None:
    with pytest.raises(ms.TokenError, match=fragment):
        ms.TokenStore.parse(text, "x")


def test_tokens_load_from_a_file_or_the_environment(tmp_path: Path) -> None:
    f = tmp_path / "tokens"
    f.write_text(TOKEN_LINES, encoding="utf-8")
    assert ms.TokenStore.load(f, {}).agents == ["duet", "gemini", "stranger"]
    assert ms.TokenStore.load(None, {ms.TOKENS_ENV: TOKEN_LINES}).agent_for(TOKENS["gemini"]) == "gemini"
    with pytest.raises(ms.TokenError, match="no tokens"):
        ms.TokenStore.load(None, {})
    with pytest.raises(ms.TokenError, match="can't read"):
        ms.TokenStore.load(tmp_path / "missing", {})


def test_new_tokens_are_long_unique_and_url_safe() -> None:
    a, b = ms.new_token(), ms.new_token()
    assert a != b and a.startswith("scout_") and len(a) > 40
    assert all(c.isalnum() or c in "-_" for c in a)


# ----- HTTP: routes, auth, origin -------------------------------------------------------


def test_health_needs_no_token(server: ms.ScoutMCP) -> None:
    assert server.handle("GET", "/healthz", {}, b"").status == 200
    assert server.handle("GET", "/elsewhere", {}, b"").status == 404


@pytest.mark.parametrize(
    "auth",
    [None, "Bearer", "Bearer wrong", "Basic " + TOKENS["duet"], "bearer  " + TOKENS["duet"] + "x"],
)
def test_a_call_without_a_valid_token_is_401(server: ms.ScoutMCP, auth: str | None) -> None:
    headers = {} if auth is None else {"Authorization": auth}
    resp = server.handle("POST", ms.ENDPOINT, headers, b"{}")
    assert resp.status == 401
    assert ("WWW-Authenticate", 'Bearer realm="scout"') in resp.headers


def test_the_bearer_scheme_is_case_blind(server: ms.ScoutMCP) -> None:
    resp = rpc(server, "ping", headers={"Authorization": "bearer " + TOKENS["duet"]})
    assert resp.status == 200 and resp.body == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_a_token_in_the_path_works_for_a_client_without_headers(server: ms.ScoutMCP) -> None:
    body = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode()
    assert server.handle("POST", f"{ms.ENDPOINT}/{TOKENS['gemini']}", {}, body).status == 200
    assert server.handle("POST", f"{ms.ENDPOINT}/{TOKENS['gemini']}?x=1", {}, body).status == 200
    assert server.handle("POST", f"{ms.ENDPOINT}/nope", {}, body).status == 401
    assert server.handle("POST", f"{ms.ENDPOINT}/", {}, body).status == 404
    assert server.handle("POST", f"{ms.ENDPOINT}/{TOKENS['gemini']}/more", {}, body).status == 404


def test_a_browser_origin_must_be_allowed(vault: Path) -> None:
    srv = ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "t"), {}, origins=[*ms.DEFAULT_ORIGINS, "https://x.dev/"])
    assert rpc(srv, "ping", headers={"Origin": "https://evil.example"}).status == 403
    assert rpc(srv, "ping", headers={"Origin": "https://claude.ai"}).status == 200
    assert rpc(srv, "ping", headers={"Origin": "https://x.dev"}).status == 200


def test_only_post_carries_messages(server: ms.ScoutMCP) -> None:
    resp = server.handle("GET", ms.ENDPOINT, {"Authorization": f"Bearer {TOKENS['duet']}"}, b"")
    assert resp.status == 405 and ("Allow", "POST") in resp.headers


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"\xff", ms.PARSE_ERROR),
        (b"{not json", ms.PARSE_ERROR),
        (b"[]", ms.INVALID_REQUEST),
        (b'{"id": 1, "method": "ping"}', ms.INVALID_REQUEST),
    ],
)
def test_a_malformed_message_is_400(server: ms.ScoutMCP, body: bytes, code: int) -> None:
    resp = server.handle("POST", ms.ENDPOINT, {"Authorization": f"Bearer {TOKENS['duet']}"}, body)
    assert resp.status == 400 and resp.body["error"]["code"] == code


def test_notifications_and_responses_get_202(server: ms.ScoutMCP) -> None:
    assert rpc(server, "notifications/initialized", msg_id=None).status == 202
    resp = server.handle(
        "POST", ms.ENDPOINT, {"Authorization": f"Bearer {TOKENS['duet']}"}, b'{"jsonrpc":"2.0","id":3,"result":{}}'
    )
    assert resp.status == 202 and resp.body is None


def test_an_unsupported_protocol_header_is_400(server: ms.ScoutMCP) -> None:
    assert rpc(server, "ping", headers={"MCP-Protocol-Version": "1999-01-01"}).status == 400
    assert rpc(server, "ping", headers={"MCP-Protocol-Version": "2025-06-18"}).status == 200


# ----- JSON-RPC ------------------------------------------------------------------------


def test_initialize_negotiates_the_version_and_offers_tools(server: ms.ScoutMCP) -> None:
    result = rpc(server, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}}).body["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "scout" and "search" in result["instructions"]
    newer = rpc(server, "initialize", {"protocolVersion": "2099-01-01"}).body["result"]
    assert newer["protocolVersion"] == ms.PROTOCOL_VERSIONS[0]


def test_tools_list_offers_the_read_only_verbs(server: ms.ScoutMCP) -> None:
    tools = rpc(server, "tools/list").body["result"]["tools"]
    assert [t["name"] for t in tools] == list(aq.VERBS)
    for t in tools:
        assert t["annotations"]["readOnlyHint"] is True and t["annotations"]["destructiveHint"] is False
        assert t["inputSchema"]["type"] == "object"
    search = next(t for t in tools if t["name"] == "search")
    assert search["inputSchema"]["properties"]["scope"]["enum"] == list(aq.SCOPES)


@pytest.mark.parametrize(
    ("method", "params", "code"),
    [
        ("resources/list", {}, ms.METHOD_NOT_FOUND),
        ("tools/call", {"name": "delete"}, ms.INVALID_PARAMS),
        ("tools/call", {"name": "info", "arguments": []}, ms.INVALID_PARAMS),
    ],
)
def test_an_rpc_error_answers_with_the_id(server: ms.ScoutMCP, method: str, params: Any, code: int) -> None:
    resp = rpc(server, method, params, msg_id="abc")
    assert resp.status == 200 and resp.body["id"] == "abc" and resp.body["error"]["code"] == code


def test_params_must_be_an_object(server: ms.ScoutMCP) -> None:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": [1]}).encode()
    resp = server.handle("POST", ms.ENDPOINT, {"Authorization": f"Bearer {TOKENS['duet']}"}, body)
    assert resp.body["error"]["code"] == ms.INVALID_PARAMS


# ----- the tools: who is asking comes from the token ----------------------------------------


def test_each_token_reads_as_its_own_agent(server: ms.ScoutMCP) -> None:
    duet = tool(server, "info", "duet")["structuredContent"]
    gemini = tool(server, "info", "gemini")["structuredContent"]
    stranger = tool(server, "info", "stranger")["structuredContent"]
    assert (duet["agent"], duet["reader"]) == ("duet", "delegate:duet")
    assert duet["results"]["view"] == {"kind": "delegate", "includes_private": True}
    assert (gemini["reader"], gemini["results"]["view"]["includes_private"]) == ("delegate:gemini", False)
    assert (stranger["reader"], stranger["results"]["view"]["kind"]) == ("elsewhere", "elsewhere")


def test_private_notes_reach_only_an_include_private_agent(server: ms.ScoutMCP) -> None:
    sam = tool(server, "get", "duet", ref=SAM)
    assert sam["isError"] is False and sam["structuredContent"]["results"]["private"] is True
    for agent in ("gemini", "stranger"):
        denied = tool(server, "get", agent, ref=SAM)
        assert denied["isError"] is True
        assert denied["structuredContent"]["error"]["kind"] == "denied"
        for words in ("contractor", "sam", "billing", "permit", "draft"):
            out = tool(server, "search", agent, query=words, scope="all")
            no_canaries(json.dumps(out))
            assert SAM not in json.dumps(out)


def test_search_get_and_related_answer_like_the_cli(server: ms.ScoutMCP) -> None:
    found = tool(server, "search", "gemini", query="widget", scope="people", limit=5)["structuredContent"]
    assert [r["path"] for r in found["results"]] == [PRIYA]
    assert found["query"] == {"text": "widget", "terms": ["widget"], "scope": "people", "limit": 5}
    priya = tool(server, "get", "gemini", ref="Priya", max_bytes=10)["structuredContent"]["results"]
    assert priya["path"] == PRIYA and priya["truncated"] is True
    near = tool(server, "related", "stranger", name="priya", hops=1)["structuredContent"]
    assert near["entity"] == {"name": "priya", "path": PRIYA}


def test_changes_list_and_links_answer_like_the_cli(server: ms.ScoutMCP) -> None:
    changed = tool(server, "changes", "gemini", since="1w")["structuredContent"]
    assert changed["ok"] is True and all(n["path"] != SAM for c in changed["results"] for n in c["notes"])
    people = tool(server, "list", "duet", folder="knowledge-base/people")["structuredContent"]["results"]
    assert [n["path"] for n in people["notes"]] == [PRIYA, SAM]
    hidden = tool(server, "list", "gemini", folder="knowledge-base/people")["structuredContent"]["results"]
    assert [n["path"] for n in hidden["notes"]] == [PRIYA]
    links = tool(server, "links", "gemini", ref="priya")["structuredContent"]["results"]
    # The line that links sam is redacted from gemini's view, as from its mirror: no link, not even unresolved.
    assert links["links_to"] == [] and links["unresolved"] == []
    for agent in ("gemini", "stranger"):
        for verb, args in (("changes", {"since": "1w"}), ("list", {"folder": ""}), ("links", {"ref": "widget"})):
            no_canaries(json.dumps(tool(server, verb, agent, **args)))


def test_changes_stops_at_its_limit(server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import delta as delta_mod

    seen: list[str] = []
    real = delta_mod.commit_changes
    monkeypatch.setattr(delta_mod, "commit_changes", lambda root, c: seen.append(c.sha) or real(root, c))
    out = tool(server, "changes", "duet", since="1w", limit=1)["structuredContent"]
    assert len(out["results"]) == 1 and out["truncated"] is True
    # The fixture's config commit (no note), the one it shows and the one that says there are more: not the week.
    assert len(seen) == 3


@pytest.fixture
def stuck(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[threading.Event, list[str]]]:
    """``related`` blocks until the event is set; each run is listed (by entity name)."""
    release = threading.Event()
    runs: list[str] = []
    real = aq.related

    def slow(vault: Path, reader: str, name: str, hops: int) -> aq.QueryResult:
        runs.append(name)
        assert release.wait(10)
        return real(vault, reader, name, hops)

    monkeypatch.setattr(aq, "related", slow)
    yield release, runs
    release.set()


def _in_thread(fn: Any, *args: Any, **kwargs: Any) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []
    thread = threading.Thread(target=lambda: out.append(fn(*args, **kwargs)), daemon=True)
    thread.start()
    return thread, out


def _until(check: Any, timeout: float = 5.0) -> None:
    import time

    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out waiting"
        time.sleep(0.01)


def test_a_slow_call_doesnt_hold_up_the_others(server: ms.ScoutMCP, stuck: tuple[threading.Event, list[str]]) -> None:
    release, runs = stuck
    thread, out = _in_thread(tool, server, "related", "duet", name="priya")
    _until(lambda: runs)
    assert tool(server, "info", "duet")["isError"] is False  # answered while related is still running
    assert tool(server, "search", "gemini", query="widget")["isError"] is False
    release.set()
    thread.join(5)
    assert out and out[0]["isError"] is False


def test_a_call_past_its_time_is_told_so_and_its_answer_waits_for_the_retry(
    server: ms.ScoutMCP, stuck: tuple[threading.Event, list[str]]
) -> None:
    release, runs = stuck
    lines: list[str] = []
    server.log, server.call_timeout = lines.append, 0.05
    first = tool(server, "related", "duet", name="priya")
    assert first["isError"] is True and first["structuredContent"]["error"]["kind"] == "timed_out"
    release.set()
    _until(lambda: any("kept for its retry" in line for line in lines))
    again = tool(server, "related", "duet", name="priya")
    assert again["isError"] is False and again["structuredContent"]["command"] == "related"
    assert runs == ["priya"]  # the retry took the kept answer: related ran once
    server.call_timeout = ms.CALL_TIMEOUT_S  # a loaded runner mustn't turn this one into an "ask again"
    assert tool(server, "related", "duet", name="priya")["isError"] is False
    assert runs == ["priya", "priya"]  # a kept answer is handed out once; the next call runs afresh


def test_the_same_call_asked_twice_runs_once(server: ms.ScoutMCP, stuck: tuple[threading.Event, list[str]]) -> None:
    release, runs = stuck
    a, out_a = _in_thread(tool, server, "related", "duet", name="priya")
    _until(lambda: runs)
    b, out_b = _in_thread(tool, server, "related", "duet", name="priya")
    _until(lambda: server._waiting.get(next(iter(server._running), ("", "", "")), 0) == 2)
    release.set()
    a.join(5)
    b.join(5)
    assert runs == ["priya"]
    assert out_a[0]["structuredContent"] == out_b[0]["structuredContent"]
    # another agent's call is its own, even with the same arguments: it reads as another reader
    assert tool(server, "related", "gemini", name="priya")["structuredContent"]["agent"] == "gemini"
    assert runs == ["priya", "priya"]


def test_a_call_that_never_gets_a_worker_is_told_busy_and_doesnt_run(
    vault: Path, stuck: tuple[threading.Event, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    release, runs = stuck
    server = ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "test"), {}, workers=1, log=lambda _l: None)
    infos: list[str] = []
    real_info = aq.info
    monkeypatch.setattr(aq, "info", lambda v, who, agent: infos.append(agent) or real_info(v, who, agent))
    thread, _out = _in_thread(tool, server, "related", "duet", name="priya")
    _until(lambda: runs)  # the one worker is inside the stub, held until release: the pool is full
    server.call_timeout = 0.05  # only the queued call waits this little; nothing can run it meanwhile
    busy = tool(server, "info", "duet")
    assert busy["isError"] is True and busy["structuredContent"]["error"]["kind"] == "busy"
    assert server._running.keys() == {k for k in server._running if k[1] == "related"}  # info left the queue
    release.set()
    thread.join(5)
    server.call_timeout = ms.CALL_TIMEOUT_S  # the call after it is judged on what it says, not on the runner's speed
    assert tool(server, "info", "duet")["isError"] is False
    assert infos == ["duet"]  # the refused call never ran late; only this one ran


def test_a_proposal_behind_a_stuck_one_is_told_busy(server: ms.ScoutMCP) -> None:
    server.busy_wait = 0.05
    with server._proposal_lock(""), pytest.raises(ms._Busy):  # proposals still go one at a time
        with server._turn():
            pass


def test_each_call_logs_where_its_time_went_without_what_it_asked(server: ms.ScoutMCP) -> None:
    lines: list[str] = []
    server.log = lines.append
    tool(server, "search", "duet", query="widget rollout", scope="all", limit=3)
    (line,) = [entry for entry in lines if entry.startswith("call search")]
    assert line.startswith("call search duet scope=all limit=3: ok in ")
    # The counts are always there; a phase under 1 ms (a warm index on a tiny vault) is left out.
    assert all(f" {k}=" in line or f"({k}=" in line for k in ("files", "index", "grep", "searched", "results"))
    assert "widget" not in line and "rollout" not in line and "knowledge-base" not in line


def test_a_search_out_of_time_says_its_answer_is_partial(server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    import dataclasses

    from scout.kb import read as kb_read

    real = kb_read.search_within
    monkeypatch.setattr(kb_read, "search_within", lambda *a, **kw: dataclasses.replace(real(*a, **kw), searched=1))
    out = tool(server, "search", "duet", query="widget", scope="all")["structuredContent"]
    assert out["partial"] is True and out["searched_notes"] == 1 and out["notes_in_scope"] > 1
    assert out["truncated"] is True
    monkeypatch.setattr(kb_read, "search_within", real)
    whole = tool(server, "search", "duet", query="widget", scope="all")["structuredContent"]
    assert whole["partial"] is False and whole["searched_notes"] == whole["notes_in_scope"]


def test_a_search_out_of_time_before_its_first_note_says_ask_again_not_nothing_found(server: ms.ScoutMCP) -> None:
    server.search_budget = -1.0  # the time went before the scan started (a cold index, labelling every note)
    out = tool(server, "search", "duet", query="widget", scope="all")
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "timed_out"
    assert "ask again" in out["structuredContent"]["error"]["message"]
    assert "results" not in out["structuredContent"]
    assert "partial" in next(t for t in ms.TOOLS if t["name"] == "search")["description"]


def test_an_ask_again_answer_isnt_kept_for_the_retry(server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def slow(*_a: Any, **_kw: Any) -> aq.QueryResult:
        assert release.wait(10)
        raise aq.QueryError("timed_out", "ask again", 2)

    monkeypatch.setattr(aq, "search", slow)
    lines: list[str] = []
    server.log, server.call_timeout = lines.append, 0.05
    assert tool(server, "search", "duet", query="widget")["structuredContent"]["error"]["kind"] == "timed_out"
    release.set()
    _until(lambda: any(line.startswith("call search duet") for line in lines))
    assert server._late == {}  # the retry runs afresh rather than being told "ask again" once more


def test_a_calls_log_line_shows_only_values_in_a_shape_the_verb_takes(server: ms.ScoutMCP) -> None:
    lines: list[str] = []
    server.log = lines.append
    tool(server, "search", "duet", query="x", scope="Acme deal\ncall get duet: ok", limit="5")
    tool(server, "changes", "duet", since="2d\ncall get duet: ok in 1ms", limit=True)
    tool(server, "changes", "duet", since="Acme 2026-12-01")
    tool(server, "changes", "duet", since=" 2026-12-01 ", limit=3)
    tool(server, "related", "duet", name="priya", hops=1)
    assert len(lines) == 5 and all("\n" not in line and "\r" not in line for line in lines)
    assert lines[0].startswith("call search duet scope=? limit=?: error ")
    assert lines[1].startswith("call changes duet limit=? since=?: error")
    assert lines[2].startswith("call changes duet since=?: error")
    assert lines[3].startswith("call changes duet limit=3 since=2026-12-01: ok")
    assert lines[4].startswith("call related duet hops=1: ")
    assert not any("Acme" in line or "ok in 1ms" in line for line in lines)


@pytest.mark.parametrize(
    ("key", "value", "shown"),
    [
        ("scope", "all", "all"),
        ("scope", "all\n", "?"),
        ("scope", ["all"], "?"),
        ("limit", 7, "7"),
        ("limit", 7.0, "?"),
        ("limit", False, "?"),
        ("since", "8h", "8h"),
        ("since", "1w\n", "1w"),
        ("since", "2026-12-01T10:00Z", "2026-12-01T10:00Z"),
        ("since", "a" * 40, "a" * 40),
        ("since", "HEAD~3", "?"),
        ("since", "\uff12d", "?"),
        ("since", 3, "?"),
    ],
)
def test_logged_args_are_validated(key: str, value: Any, shown: str) -> None:
    assert ms._logged_arg(key, value) == shown


@pytest.fixture
def own_vault(tmp_path: Path) -> Path:
    """A vault of this test's own, so it may change the privacy policy."""
    clear_frontmatter_cache()
    vault = build_privacy_vault(tmp_path)
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    commit_files(vault, "list the delegates")
    return vault


def _set_delegates(vault: Path, block: str) -> None:
    config = vault / "scout-config.yaml"
    text = config.read_text(encoding="utf-8")
    assert DELEGATES_BLOCK in text
    config.write_text(text.replace(DELEGATES_BLOCK, block), encoding="utf-8")


def test_a_kept_answer_never_goes_to_a_retry_after_the_owner_narrowed_the_view(
    own_vault: Path, stuck: tuple[threading.Event, list[str]]
) -> None:
    release, runs = stuck
    server = ms.ScoutMCP(own_vault, ms.TokenStore.parse(TOKEN_LINES, "test"), {})
    lines: list[str] = []
    server.log, server.call_timeout = lines.append, 0.05
    first = tool(server, "related", "duet", name="priya")
    assert first["structuredContent"]["error"]["kind"] == "timed_out"
    _set_delegates(own_vault, "  delegates:\n    gemini: {}\n")  # the owner drops duet meanwhile
    release.set()
    _until(lambda: any("kept for its retry" in line for line in lines))
    server.call_timeout = ms.CALL_TIMEOUT_S
    again = tool(server, "related", "duet", name="priya")["structuredContent"]
    # Never the kept answer: duet is still listed in the committed config, so the live config dropping it
    # refuses it (never reads it as elsewhere), and nothing runs for the retry.
    assert again["reader"] is None and again["error"]["kind"] == "view_unavailable"
    assert runs == ["priya"]


def test_a_call_after_the_policy_changed_doesnt_join_a_run_under_the_old_one(
    own_vault: Path, stuck: tuple[threading.Event, list[str]]
) -> None:
    release, runs = stuck
    server = ms.ScoutMCP(own_vault, ms.TokenStore.parse(TOKEN_LINES, "test"), {})
    a, out_a = _in_thread(tool, server, "related", "duet", name="priya")
    _until(lambda: runs)
    # the same reader, a narrower view: duet no longer sees private notes
    _set_delegates(own_vault, "  delegates:\n    gemini: {}\n    duet: {}\n")
    b, out_b = _in_thread(tool, server, "related", "duet", name="priya")
    _until(lambda: len(runs) == 2)  # a run of its own, not the one under the wider view
    release.set()
    a.join(5)
    b.join(5)
    assert out_a[0]["structuredContent"]["reader"] == out_b[0]["structuredContent"]["reader"] == "delegate:duet"
    assert server._running == {} and server._late == {}  # both answered: nothing left over to hand out


def test_a_reader_refusal_still_fails_as_a_refusal(vault: Path) -> None:
    pinned = ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "t"), {"SCOUT_READER": "delegate:duet"})
    log = vault / ".scout-logs" / "kb-reads.jsonl"
    before = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
    refused = tool(pinned, "info", "gemini")["structuredContent"]
    assert (refused["reader"], refused["error"]["kind"]) == (None, "reader_refused")
    bad = tool(pinned, "info", "gemini", anything=1)["structuredContent"]  # bad arguments are still said first
    assert bad["error"]["kind"] == "bad_arguments"
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()[before:]]
    assert [(r["command"], r["agent"], r["reader"]) for r in rows] == [
        ("mcp-info", "gemini", "delegate:duet"),
        ("mcp-info", "gemini", "delegate:duet"),
    ]


class _PerCallerTimeout(ms.ScoutMCP):
    """A server whose ``call_timeout`` is read per calling thread: the thread named ``first`` reads it
    only once ``joined`` is set, so its wait can't run out before the second caller has joined."""

    joined = threading.Event()

    @property  # type: ignore[override]
    def call_timeout(self) -> float:
        if threading.current_thread().name == "first":
            assert self.joined.wait(10)
            return 0.05
        return 10.0

    @call_timeout.setter
    def call_timeout(self, _value: float) -> None:
        pass


def test_a_caller_that_joined_a_queued_call_keeps_waiting_when_the_first_gives_up(
    vault: Path, stuck: tuple[threading.Event, list[str]]
) -> None:
    release, runs = stuck
    server = _PerCallerTimeout(vault, ms.TokenStore.parse(TOKEN_LINES, "test"), {}, workers=1, log=lambda _l: None)
    server.joined = threading.Event()
    held, _held_out = _in_thread(tool, server, "related", "gemini", name="priya")  # the only worker, stuck
    _until(lambda: runs)
    out_a: list[Any] = []
    out_b: list[Any] = []
    a = threading.Thread(target=lambda: out_a.append(tool(server, "info", "duet")), name="first", daemon=True)
    b = threading.Thread(target=lambda: out_b.append(tool(server, "info", "duet")), name="second", daemon=True)
    a.start()
    _until(lambda: 1 in server._waiting.values())
    b.start()
    _until(lambda: 2 in server._waiting.values())  # b joined a's queued call
    server.joined.set()
    a.join(5)
    assert out_a and out_a[0]["structuredContent"]["error"]["kind"] == "timed_out"  # a gave up alone
    assert any(k[1] == "info" for k in server._running)  # the call is still queued for b
    release.set()
    b.join(5)
    held.join(5)
    assert out_b and out_b[0]["isError"] is False and out_b[0]["structuredContent"]["command"] == "info"


def test_changes_since_cant_search_commit_messages(server: ms.ScoutMCP) -> None:
    """``HEAD^{/private}`` finds the fixture's "private only" commit; ``HEAD^{/NOPE}`` finds nothing. An agent
    is told the same for both, so it can't learn the subjects of commits it can't see one guess at a time."""
    errors = []
    for since in ("HEAD^{/private}", "HEAD^{/NOPE}", ":/private", "HEAD~1"):
        out = tool(server, "changes", "duet", since=since)
        assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "bad_since", out
        errors.append(out["structuredContent"]["error"]["message"].replace(repr(since), "<since>"))
    assert len(set(errors)) == 1


def test_changes_says_when_the_window_was_capped(server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aq, "MAX_EXAMINED", 1)
    out = tool(server, "changes", "duet", since="1w", limit=50)["structuredContent"]
    assert out["truncated"] is True and "newest 1 commits" in out["capped"]
    monkeypatch.setattr(aq, "MAX_EXAMINED", 50)
    whole = tool(server, "changes", "duet", since="1w", limit=50)["structuredContent"]
    assert whole["truncated"] is False and "capped" not in whole


@pytest.mark.parametrize("folder", ["knowledge-base/peopl?", "knowledge-base/[p]eople", "knowledge-base/*"])
def test_list_refuses_a_folder_with_glob_characters(server: ms.ScoutMCP, folder: str) -> None:
    out = tool(server, "list", "gemini", folder=folder)
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "bad_folder", out


def test_nothing_found_is_an_answer_not_an_error(server: ms.ScoutMCP) -> None:
    out = tool(server, "search", query="zeppelin")
    assert out["isError"] is False and out["structuredContent"]["ok"] is False
    assert tool(server, "get", ref="Nobody At All")["isError"] is False


@pytest.mark.parametrize(
    ("verb", "arguments", "kind"),
    [
        ("search", {}, "bad_arguments"),
        ("search", {"query": 3}, "bad_arguments"),
        ("search", {"query": "x", "limit": True}, "bad_arguments"),
        ("search", {"query": "x", "limit": "5"}, "bad_arguments"),
        ("search", {"query": "x", "scope": "everything"}, "bad_scope"),
        ("search", {"query": "x", "limit": 51}, "bad_limit"),
        ("search", {"query": "x", "regex": True}, "bad_arguments"),
        ("get", {"ref": "../outside.md"}, "bad_path"),
        ("related", {"name": "priya", "hops": 9}, "bad_hops"),
        ("info", {"anything": 1}, "bad_arguments"),
    ],
)
def test_bad_arguments_are_tool_errors(server: ms.ScoutMCP, verb: str, arguments: dict[str, Any], kind: str) -> None:
    out = tool(server, verb, **arguments)
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == kind


def test_a_kb_error_is_a_tool_error(server: ms.ScoutMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.errors import KBError

    def boom(*_a: Any) -> aq.QueryResult:
        raise KBError("graph unreadable")

    monkeypatch.setattr(aq, "info", boom)
    out = tool(server, "info")
    assert out["isError"] is True and out["structuredContent"]["error"]["kind"] == "kb_error"


def test_the_servers_own_reader_pins_every_token(vault: Path) -> None:
    pinned = ms.ScoutMCP(vault, ms.TokenStore.parse(TOKEN_LINES, "t"), {"SCOUT_READER": "delegate:duet"})
    assert tool(pinned, "info", "duet")["structuredContent"]["reader"] == "delegate:duet"
    refused = tool(pinned, "info", "gemini")
    assert refused["isError"] is True and refused["structuredContent"]["error"]["kind"] == "reader_refused"


def test_every_call_is_audited_with_the_tokens_agent(server: ms.ScoutMCP, vault: Path) -> None:
    log = vault / ".scout-logs" / "kb-reads.jsonl"
    before = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
    tool(server, "search", "stranger", query="widget")
    tool(server, "get", "gemini", ref=SAM)
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()[before:]]
    assert [(r["command"], r["agent"], r["reader"]) for r in rows] == [
        ("mcp-search", "stranger", "elsewhere"),
        ("mcp-get", "gemini", "delegate:gemini"),
    ]
    assert rows[0]["paths_returned"] >= 1 and rows[1]["paths_denied"] == 1
    assert all("widget" not in json.dumps(r) for r in rows)


# ----- over a real socket ---------------------------------------------------------------


@pytest.fixture
def live(server: ms.ScoutMCP) -> Iterator[tuple[str, int, list[str]]]:
    lines: list[str] = []
    httpd = ms.make_server(server, "127.0.0.1", 0, log=lines.append)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[:2]
    try:
        yield str(host), int(port), lines
    finally:
        httpd.shutdown()
        httpd.server_close()


def _post(host: str, port: int, path: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.request("POST", path, body=body, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data


def test_a_session_over_http(live: tuple[str, int, list[str]]) -> None:
    host, port, lines = live
    auth = {"Authorization": f"Bearer {TOKENS['duet']}", "Content-Type": "application/json"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
    status, headers, data = _post(host, port, ms.ENDPOINT, json.dumps(init).encode(), auth)
    assert status == 200 and headers["content-type"] == "application/json"
    assert json.loads(data)["result"]["protocolVersion"] == "2025-06-18"
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert _post(host, port, ms.ENDPOINT, json.dumps(note).encode(), auth)[0] == 202
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get", "arguments": {"ref": SAM}}}
    path = f"{ms.ENDPOINT}/{TOKENS['duet']}"
    status, _h, data = _post(host, port, path, json.dumps(call).encode(), {"Content-Type": "application/json"})
    assert status == 200 and json.loads(data)["result"]["structuredContent"]["results"]["path"] == SAM
    # the log never shows a token from the path
    assert lines and not any(TOKENS["duet"] in line for line in lines)
    assert any(f"{ms.ENDPOINT}/…" in line for line in lines)


def test_an_oversized_body_is_413(live: tuple[str, int, list[str]]) -> None:
    host, port, _lines = live
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.putrequest("POST", ms.ENDPOINT)
    conn.putheader("Content-Length", str(ms.MAX_BODY + 1))
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.putrequest("POST", ms.ENDPOINT)
    conn.putheader("Content-Length", "lots")
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()


def test_head_health_has_no_body(live: tuple[str, int, list[str]]) -> None:
    host, port, _lines = live
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.request("HEAD", ms.HEALTH)
    resp = conn.getresponse()
    assert resp.status == 200 and resp.read() == b""
    conn.close()


def test_the_request_log_shows_the_servers_own_routes(live: tuple[str, int, list[str]]) -> None:
    host, port, lines = live
    word = "word-7731"
    for request, status, shown in (
        (f"GET {ms.HEALTH}?x={word} HTTP/1.1", 200, f"GET {ms.HEALTH} 200"),
        (f"GET {ms.ENDPOINT}?x={word} HTTP/1.1", 401, f"GET {ms.ENDPOINT} 401"),
        (f"GET {ms.ENDPOINT}/{word} HTTP/1.1", 401, f"GET {ms.ENDPOINT}/… 401"),
        (f"GET /{word}?x={word} HTTP/1.1", 404, "GET /… 404"),
        (f"PUT {ms.ENDPOINT}/{word} HTTP/1.1", 501, f"PUT {ms.ENDPOINT}/… 501"),
        (f"{word} {ms.ENDPOINT} HTTP/1.1", 501, f"? {ms.ENDPOINT} 501"),
        (f"GET {ms.ENDPOINT}/{word} HTTP/9.9", 505, "? /… 505"),
        (f"GET {ms.ENDPOINT}/{word} x HTTP/1.1", 400, "? /… 400"),
        (f"{ms.ENDPOINT}/{word}", 400, "? /… 400"),
    ):
        del lines[:]
        answer = b""
        with socket.create_connection((host, port), timeout=60) as conn:
            conn.sendall(f"{request}\r\nConnection: close\r\n\r\n".encode())
            while more := conn.recv(4096):
                answer += more
        assert str(status).encode() in answer and word.encode() not in answer, request
        assert lines == [f"{host} {shown}"], request


# ----- the CLI ---------------------------------------------------------------------------


def test_mcp_token_prints_a_token_and_its_line() -> None:
    result = runner.invoke(app, ["mcp", "token", "Duet"])
    assert result.exit_code == 0, result.output
    lines = [line.strip() for line in result.stdout.splitlines()]
    token = lines[1]
    assert lines[3] == f"duet {ms.token_hash(token)}"
    assert runner.invoke(app, ["mcp", "token", "not valid"]).exit_code == 2


def test_mcp_serve_needs_tokens_and_a_vault(vault: Path, tmp_path: Path) -> None:
    result = runner.invoke(app, ["mcp", "serve", "--repo", str(vault)], env={})
    assert result.exit_code == 2 and "no tokens" in result.stderr
    result = runner.invoke(app, ["mcp", "serve"], env={ms.TOKENS_ENV: TOKEN_LINES, "HOME": str(tmp_path)})
    assert result.exit_code == 2 and "no Scout vault" in result.stderr


def test_mcp_serve_says_what_each_token_sees_then_serves(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    served: list[ms.ScoutMCP] = []

    class FakeServer:
        server_address = ("127.0.0.1", 9999)

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            served.append(app_seen[0])

    app_seen: list[ms.ScoutMCP] = []

    def fake_make(app_: ms.ScoutMCP, host: str, port: int, log: Any = None) -> FakeServer:
        app_seen.append(app_)
        return FakeServer()

    monkeypatch.setattr(ms, "make_server", fake_make)
    env = {ms.TOKENS_ENV: TOKEN_LINES + f"\nnobody {ms.token_hash('n')}", "SCOUT_READER": "delegate:nobody"}
    result = runner.invoke(app, ["mcp", "serve", "--repo", str(vault), "--allow-origin", "https://x.dev"], env=env)
    assert result.exit_code == 0, result.output
    assert "nobody reads as delegate:nobody: sees nothing" in result.stderr
    assert "duet refused" in result.stderr
    assert "on http://127.0.0.1:9999/mcp" in result.stderr
    assert served and "https://x.dev" in served[0].origins

    env = {ms.TOKENS_ENV: TOKEN_LINES}
    result = runner.invoke(app, ["mcp", "serve", "--repo", str(vault)], env=env)
    assert "duet reads as delegate:duet, private notes included" in result.stderr
    assert "stranger reads as elsewhere" in result.stderr


def test_a_delegate_checkout_may_serve() -> None:
    env = {"SCOUT_READER": "delegate:duet"}
    assert delegate_write_refusal(["mcp", "serve", "--port", "1"], env) is None
    assert delegate_write_refusal(["mcp", "token", "duet"], env) is None


def test_a_refusal_over_http_carries_its_headers(live: tuple[str, int, list[str]]) -> None:
    host, port, _lines = live
    status, headers, data = _post(host, port, ms.ENDPOINT, b"{}", {"Content-Type": "application/json"})
    assert status == 401 and headers["www-authenticate"] == 'Bearer realm="scout"'
    assert json.loads(data)["error"]["message"] == "a valid Scout token is required"
