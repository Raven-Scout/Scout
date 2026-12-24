"""``scoutctl mcp serve --accounts``: each account's limits (:mod:`scout.mcp_limits`) and its log of calls
(:mod:`scout.mcp_audit`).

Two made-up accounts on one server, as in ``test_mcp_accounts.py``. The tests hold the limits to one rule, that what
one account does never makes another wait or be refused, and the log to another, that nothing a client typed and
nothing a note holds is ever in it.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import mcp_accounts as ma
from scout import mcp_audit
from scout import mcp_limits as ml
from scout import mcp_server as ms
from scout.cli import app
from scout.kb import agent_query as aq
from tests.unit.test_mcp_accounts import (
    AGENT,
    SPECS,
    accounts_doc,
    build_vault,
    make_clone,
    rpc,
    token,
    tool,
    write_accounts,
)

runner = CliRunner()


class Clock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _until(check: Callable[[], Any], timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.fixture(scope="module")
def vaults(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("limits").resolve()
    return {account: build_vault(root, account) for account in ("alpha", "bravo")}


class Hosted:
    """A server for alpha and bravo with an accounts file of its own, a clock of its own, and an audit folder."""

    def __init__(self, vaults: dict[str, Path], root: Path, **inboxes: dict[str, Path]) -> None:
        self.doc = accounts_doc(vaults, inboxes)
        self.file = root / "accounts.yaml"
        self.write()
        self.clock = Clock()
        self.lines: list[str] = []
        self.audit = mcp_audit.CallAudit(root / "audit", ticks=self.clock).open()
        self.audit.log = self.lines.append
        grants = ma.AccountsFile(self.file, {})
        self.srv = ms.ScoutMCP(None, None, {}, grants=grants, log=self.lines.append, audit=self.audit)
        self.srv.meter = ml.Meter(self.clock)

    def write(self) -> None:
        write_accounts(self.file, self.doc)

    def limit(self, account: str | None = None, **limits: int) -> None:
        """Set ``limits`` for ``account``, or for every account."""
        at = self.doc if account is None else next(a for a in self.doc["accounts"] if a["id"] == account)
        at["limits"] = limits
        self.write()

    def rows(self, account: str) -> list[dict[str, Any]]:
        path = self.audit.path(account)
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def hosted(vaults: dict[str, Path], tmp_path: Path) -> Hosted:
    return Hosted(vaults, tmp_path)


# ----- the bucket -------------------------------------------------------------------------------------------------


def test_a_meter_allows_a_burst_then_the_rate_it_refills_at() -> None:
    clock = Clock()
    meter = ml.Meter(clock)
    assert [meter.take("a", "requests", 3, 60.0) for _ in range(3)] == [0.0, 0.0, 0.0]
    assert meter.take("a", "requests", 3, 60.0) == pytest.approx(20.0)
    assert meter.take("a", "requests", 3, 60.0) == pytest.approx(20.0)  # being refused costs nothing
    clock.now += 19.9
    assert 0 < meter.take("a", "requests", 3, 60.0) < 0.2
    clock.now += 0.2
    assert meter.take("a", "requests", 3, 60.0) == 0.0
    clock.now += 3600.0  # a long rest never saves up more than one allowance
    assert [meter.take("a", "requests", 3, 60.0) for _ in range(3)] == [0.0, 0.0, 0.0]
    assert meter.take("a", "requests", 3, 60.0) > 0


def test_a_meter_keeps_accounts_and_kinds_apart() -> None:
    meter = ml.Meter(Clock())
    assert meter.take("a", "requests", 1, 60.0) == 0.0
    assert meter.take("a", "requests", 1, 60.0) > 0
    assert meter.take("b", "requests", 1, 60.0) == 0.0
    assert meter.take("a", "proposals", 1, 60.0) == 0.0


def test_changing_a_limit_keeps_what_was_used() -> None:
    meter = ml.Meter(Clock())
    for _ in range(5):
        assert meter.take("a", "requests", 5, 60.0) == 0.0
    assert [meter.take("a", "requests", 7, 60.0) for _ in range(2)] == [0.0, 0.0]  # two more, not seven
    assert meter.take("a", "requests", 7, 60.0) > 0
    assert meter.take("a", "requests", 2, 60.0) > 0


def test_asking_again_after_the_time_an_answer_gives_works() -> None:
    for size in (1, 7, 60, 100):
        clock = Clock()
        meter = ml.Meter(clock)
        for _ in range(size):
            assert meter.take("a", "x", size, ml.HOUR) == 0.0
        words = ml.wait_words(meter.take("a", "x", size, ml.HOUR))
        count, unit = words.split()
        clock.now += int(count) * (60 if unit.startswith("minute") else 1)
        assert meter.take("a", "x", size, ml.HOUR) == 0.0, words


# ----- the accounts file ------------------------------------------------------------------------------------------


def test_limits_come_from_the_defaults_the_file_and_the_account(vaults: dict[str, Path], tmp_path: Path) -> None:
    doc = accounts_doc(vaults)
    file = tmp_path / "accounts.yaml"
    write_accounts(file, doc)
    assert {g.limits for g in ma.AccountsFile(file, {}).grants()} == {ml.Limits()}
    doc["limits"] = {"requests_per_minute": 30, "calls_at_once": 1}
    doc["accounts"][0]["limits"] = {"requests_per_minute": 500}
    write_accounts(file, doc)
    alpha, bravo = (g.limits for g in ma.AccountsFile(file, {}).grants())
    assert alpha == ml.Limits(requests_per_minute=500, calls_at_once=1)
    assert bravo == ml.Limits(requests_per_minute=30, calls_at_once=1)


@pytest.mark.parametrize("where", ["file", "account"])
@pytest.mark.parametrize(
    ("limits", "why"),
    [
        (None, "must be a mapping"),
        ([1], "must be a mapping"),
        ({"requests": 5}, "unknown requests"),
        ({"requests_per_minute": 0}, "whole number from 1"),
        ({"requests_per_minute": -1}, "whole number from 1"),
        ({"requests_per_minute": True}, "whole number from 1"),
        ({"requests_per_minute": 1.5}, "whole number from 1"),
        ({"requests_per_minute": "60"}, "whole number from 1"),
        ({"proposals_per_hour": None}, "whole number from 1"),
        ({"calls_at_once": ms.WORKERS + 1}, f"whole number from 1 to {ms.WORKERS}"),
    ],
)
def test_a_bad_limits_block_is_refused(
    vaults: dict[str, Path], tmp_path: Path, where: str, limits: Any, why: str
) -> None:
    doc = accounts_doc(vaults)
    (doc if where == "file" else doc["accounts"][1])["limits"] = limits
    write_accounts(tmp_path / "accounts.yaml", doc)
    with pytest.raises(ma.AccountsError, match=why) as e:
        ma.AccountsFile(tmp_path / "accounts.yaml", {})
    assert ("account bravo" in str(e.value)) == (where == "account")


# ----- requests a minute ------------------------------------------------------------------------------------------


def test_an_account_over_its_limit_is_told_when_to_ask_again_and_no_other_is_held_up(hosted: Hosted) -> None:
    hosted.limit(requests_per_minute=3)
    for _ in range(3):
        assert tool(hosted.srv, "alpha", "duet", "get", ref="pricing")["ok"] is True
    # the account's other token shares the allowance
    over = rpc(hosted.srv, "tools/call", {"name": "get", "arguments": {"ref": "pricing"}}, tok=token("alpha", "laptop"))
    assert over.status == 200 and over.body["id"] == 1
    result = over.body["result"]
    assert result["isError"] is True and result["structuredContent"]["error"]["kind"] == "rate_limited"
    assert "try again in 21 seconds" in result["content"][0]["text"]
    assert SPECS["alpha"].canary not in json.dumps(over.body)
    assert tool(hosted.srv, "bravo", "duet", "get", ref="pricing")["ok"] is True
    hosted.clock.now += 21
    assert tool(hosted.srv, "alpha", "duet", "get", ref="pricing")["ok"] is True


def test_every_kind_of_request_counts_and_one_that_isnt_a_tool_call_gets_429(hosted: Hosted) -> None:
    hosted.limit(requests_per_minute=4)
    auth = {"Authorization": f"Bearer {token('alpha', 'duet')}"}
    assert rpc(hosted.srv, "initialize", tok=token("alpha", "duet")).status == 200
    notification = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
    assert hosted.srv.handle("POST", ms.ENDPOINT, auth, notification).status == 202
    assert hosted.srv.handle("POST", ms.ENDPOINT, auth, b"not json").status == 400
    assert rpc(hosted.srv, "ping", tok=token("alpha", "duet")).status == 200
    for resp in (
        rpc(hosted.srv, "ping", tok=token("alpha", "duet")),
        rpc(hosted.srv, "tools/list", tok=token("alpha", "duet")),
        hosted.srv.handle("POST", ms.ENDPOINT, auth, notification),
        hosted.srv.handle(
            "POST", ms.ENDPOINT, auth, b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": 7}'
        ),
    ):
        assert resp.status == 429 and ("Retry-After", "16") in resp.headers


def test_a_request_with_a_bad_token_uses_up_nobodys_allowance(hosted: Hosted) -> None:
    hosted.limit(requests_per_minute=1)
    hosted.doc["accounts"][0]["tokens"].append({"agent": AGENT, "sha256": ms.token_hash("scout_gone"), "revoked": True})
    hosted.write()
    for tok in (None, "scout_nobody", "scout_gone"):
        for _ in range(3):
            assert rpc(hosted.srv, "ping", tok=tok).status == 401
    assert rpc(hosted.srv, "ping", tok=token("alpha", "duet")).status == 200


def test_a_changed_limit_applies_to_the_next_request(hosted: Hosted) -> None:
    hosted.limit(requests_per_minute=1)
    assert rpc(hosted.srv, "ping", tok=token("alpha", "duet")).status == 200
    assert rpc(hosted.srv, "ping", tok=token("alpha", "duet")).status == 429
    hosted.limit("alpha", requests_per_minute=3)
    assert rpc(hosted.srv, "ping", tok=token("alpha", "duet")).status == 200


def test_a_server_with_one_vault_has_no_limits(vaults: dict[str, Path]) -> None:
    tokens = ms.TokenStore((("duet", ms.token_hash("scout_x")),))
    srv = ms.ScoutMCP(vaults["alpha"], tokens, {}, log=lambda _l: None)
    assert all(rpc(srv, "ping", tok="scout_x").status == 200 for _ in range(ml.Limits().requests_per_minute + 5))


# ----- calls at once ----------------------------------------------------------------------------------------------


class Held:
    """``search`` that waits to be let go, for the vaults named; every other vault's runs as ever."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *vaults: Path) -> None:
        self.release, self.runs = threading.Event(), []
        real = aq.search

        def search(vault: Path, *args: Any, **kw: Any) -> aq.QueryResult:
            if vault in vaults:
                self.runs.append(vault)
                self.release.wait(20)
            return real(vault, *args, **kw)

        monkeypatch.setattr(aq, "search", search)


def _search_in_background(srv: ms.ScoutMCP, account: str, words: list[str]) -> tuple[list[Any], dict[str, Any]]:
    out: dict[str, Any] = {}
    threads = [
        threading.Thread(target=lambda w=w: out.__setitem__(w, tool(srv, account, "duet", "search", query=w)))
        for w in words
    ]
    for t in threads:
        t.start()
    return threads, out


def test_one_accounts_slow_searches_never_hold_every_worker(
    hosted: Hosted, vaults: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held(monkeypatch, vaults["alpha"])
    words = [f"pricing w{n}" for n in range(ms.WORKERS + 2)]
    threads, out = _search_in_background(hosted.srv, "alpha", words)
    _until(lambda: len(held.runs) == 2)
    hosted.srv.call_timeout = 5.0
    assert tool(hosted.srv, "bravo", "duet", "search", query="pricing")["ok"] is True  # a worker is free for bravo
    assert len(held.runs) == 2 and hosted.srv.slots.held("alpha") == 2
    held.release.set()
    for t in threads:
        t.join(20)
    assert len(held.runs) == len(words) and all(out[w]["ok"] for w in words)  # the others had their turn
    _until(lambda: hosted.srv.slots.held("alpha") == 0)


def test_a_call_that_never_gets_its_turn_is_busy_and_doesnt_run(
    hosted: Hosted, vaults: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    hosted.limit(calls_at_once=1)
    held = Held(monkeypatch, vaults["alpha"])
    hosted.srv.call_timeout = 0.05
    assert tool(hosted.srv, "alpha", "duet", "search", query="pricing")["error"]["kind"] == "timed_out"
    # its client has gone, but the read still runs, so it keeps its slot
    assert tool(hosted.srv, "alpha", "duet", "search", query="rollout")["error"]["kind"] == "busy"
    assert len(held.runs) == 1
    held.release.set()
    _until(lambda: hosted.srv.slots.held("alpha") == 0)
    hosted.srv.call_timeout = ms.CALL_TIMEOUT_S
    assert tool(hosted.srv, "alpha", "duet", "search", query="rollout")["ok"] is True


def test_asking_again_for_a_running_call_needs_no_slot(
    hosted: Hosted, vaults: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    hosted.limit(calls_at_once=1)
    held = Held(monkeypatch, vaults["alpha"])
    hosted.srv.call_timeout = 0.05
    for _ in range(2):  # the second joins the first's run: timed out, not busy
        assert tool(hosted.srv, "alpha", "duet", "search", query="pricing")["error"]["kind"] == "timed_out"
    assert len(held.runs) == 1
    held.release.set()
    _until(lambda: any("kept for its retry" in line for line in hosted.lines))
    assert tool(hosted.srv, "alpha", "duet", "search", query="pricing")["ok"] is True
    assert len(held.runs) == 1 and hosted.srv.slots.held("alpha") == 0


def test_a_read_that_fails_or_is_cancelled_gives_its_slot_back(
    hosted: Hosted, vaults: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: Any, **_kw: Any) -> aq.QueryResult:
        raise RuntimeError("no such luck")

    with monkeypatch.context() as m:
        m.setattr(aq, "search", broken)
        with pytest.raises(RuntimeError):
            tool(hosted.srv, "alpha", "duet", "search", query="pricing")
    assert hosted.srv.slots.held("alpha") == 0
    assert hosted.rows("alpha")[-1]["outcome"] == "failed"

    held = Held(monkeypatch, vaults["alpha"], vaults["bravo"])  # every worker taken: bravo's next one is never begun
    one = ms.ScoutMCP(None, None, {}, grants=hosted.srv.grants, log=lambda _l: None, workers=1)
    one.call_timeout = 0.05
    assert tool(one, "alpha", "duet", "search", query="pricing")["error"]["kind"] == "timed_out"
    assert tool(one, "bravo", "duet", "search", query="pricing")["error"]["kind"] == "busy"
    assert one.slots.held("bravo") == 0 and one.slots.held("alpha") == 1
    held.release.set()


# ----- proposals an hour ------------------------------------------------------------------------------------------


def test_proposals_have_a_limit_of_their_own(vaults: dict[str, Path], tmp_path: Path) -> None:
    clone = make_clone(tmp_path, "alpha-duet")
    hosted = Hosted(vaults, tmp_path, alpha={"duet": clone})
    hosted.limit(proposals_per_hour=2)
    for n in range(2):
        assert tool(hosted.srv, "alpha", "duet", "propose_observation", text=f"fact {n}")["ok"] is True
    over = tool(hosted.srv, "alpha", "duet", "propose_observation", text="one more")
    assert over["error"]["kind"] == "rate_limited" and "31 minutes" in over["error"]["message"]
    assert len(list((clone / "inbox/duet").glob("*.json"))) == 2
    assert tool(hosted.srv, "alpha", "duet", "get", ref="pricing")["ok"] is True  # reads go on
    hosted.clock.now += 31 * 60
    assert tool(hosted.srv, "alpha", "duet", "propose_observation", text="one more")["ok"] is True


# ----- the log of calls -------------------------------------------------------------------------------------------


def test_each_accounts_calls_are_logged_in_its_own_file_with_nothing_of_a_note(
    vaults: dict[str, Path], tmp_path: Path
) -> None:
    clone = make_clone(tmp_path, "alpha-duet")
    hosted = Hosted(vaults, tmp_path, alpha={"duet": clone})
    me = SPECS["alpha"]
    path = f"knowledge-base/projects/{me.project}/{me.project}.md"
    rpc(hosted.srv, "initialize", {"clientInfo": {"name": "zebra-client"}}, tok=token("alpha", "duet"))
    rpc(hosted.srv, "ping", tok=token("alpha", "duet"))
    rpc(hosted.srv, "tools/list", tok=token("alpha", "duet"))
    tool(hosted.srv, "alpha", "duet", "search", query=f"zebra {me.canary}", scope="all")
    tool(hosted.srv, "alpha", "duet", "search", query="zebra")
    tool(hosted.srv, "alpha", "duet", "get", ref=path)
    tool(hosted.srv, "alpha", "duet", "get", ref="../zebra.md")
    tool(hosted.srv, "alpha", "duet", "propose_observation", text="zebra", about=me.person)
    rpc(hosted.srv, "tools/call", {"name": "zebra", "arguments": {}}, tok=token("alpha", "duet"))
    rpc(hosted.srv, "tools/call", {"name": "get", "arguments": "zebra"}, tok=token("alpha", "duet"))
    rpc(hosted.srv, "zebra/zebra", tok=token("alpha", "duet"))
    tool(hosted.srv, "bravo", "laptop", "info")

    rows = hosted.rows("alpha")
    said = [(r["call"], r["outcome"], r.get("error"), r.get("results")) for r in rows]
    assert said == [
        ("initialize", "ok", None, None),
        ("search", "ok", None, 3),
        ("search", "nothing_found", None, 0),
        ("get", "ok", None, None),
        ("get", "error", "bad_path", None),
        ("propose_observation", "ok", None, None),
        ("?", "error", "bad_call", None),
        ("get", "error", "bad_call", None),
    ]
    for row in rows:
        assert set(row) <= set(mcp_audit.FIELDS)
        assert (row["account"], row["agent"]) == ("alpha", AGENT) and row["ms"] >= 0
        assert row["ts"].endswith("+00:00")
    assert [r["call"] for r in hosted.rows("bravo")] == ["info"]
    # Not a word a client typed, nor a note's name, path or text, nor a token.
    for text in (p.read_text() for p in hosted.audit.folder.iterdir()):
        for word in ("zebra", me.canary, me.project, me.person, "knowledge-base", "scout_", token("alpha", "duet")):
            assert word not in text
    assert {p.name for p in hosted.audit.folder.iterdir()} == {"alpha.jsonl", "bravo.jsonl"}
    assert all((p.stat().st_mode & 0o077) == 0 for p in (hosted.audit.folder, *hosted.audit.folder.iterdir()))


def test_requests_over_the_limit_get_one_row_a_minute(hosted: Hosted) -> None:
    hosted.limit(requests_per_minute=1)
    assert tool(hosted.srv, "alpha", "duet", "info")["ok"] is True
    for _ in range(50):
        tool(hosted.srv, "alpha", "duet", "get", ref="pricing")
    refused = [r for r in hosted.rows("alpha") if r["outcome"] == "refused"]
    assert [(r["call"], r["error"], r["times"]) for r in refused] == [("get", "rate_limited", 1)]
    hosted.clock.now += 61  # the account's next call brings what was held back
    assert tool(hosted.srv, "alpha", "duet", "info")["ok"] is True
    rows = hosted.rows("alpha")
    assert (rows[-2]["outcome"], rows[-2]["times"]) == ("refused", 49) and rows[-1]["call"] == "info"
    tool(hosted.srv, "alpha", "duet", "info")
    tool(hosted.srv, "alpha", "duet", "info")
    hosted.audit.close()
    hosted.audit.close()
    assert sum(r.get("times", 0) for r in hosted.rows("alpha")) == 52
    assert hosted.rows("bravo") == []


def test_an_expired_or_revoked_token_is_logged_and_an_unknown_one_isnt(hosted: Hosted) -> None:
    hosted.doc["accounts"][0]["tokens"] += [
        {"agent": AGENT, "sha256": ms.token_hash("scout_old"), "expires": "2026-01-01T00:00:00Z"},
        {"agent": AGENT, "sha256": ms.token_hash("scout_gone"), "revoked": True},
    ]
    hosted.write()
    for tok in ("scout_old", "scout_gone", "scout_gone", "scout_nobody", None):
        rpc(hosted.srv, "ping", tok=tok)
    assert [(r["call"], r["outcome"], r["error"], r["times"]) for r in hosted.rows("alpha")] == [
        ("request", "refused", "expired", 1),
        ("request", "refused", "revoked", 1),
    ]
    assert [p.name for p in hosted.audit.folder.iterdir()] == ["alpha.jsonl"]


def test_a_signed_in_person_is_logged_by_their_tag(vaults: dict[str, Path], tmp_path: Path) -> None:
    hosted = Hosted(vaults, tmp_path)
    tag = ma.person_tag("https://sign-in.example.com", "user_01PRIYA")
    grant = ma.Grant("alpha", AGENT, vaults["alpha"], {}, person=tag, limits=ml.Limits(requests_per_minute=1))
    revoked = ma.Lookup(None, "uninvited", "alpha", AGENT, subject="user_01PRIYA")

    class SignedIn:
        found: ma.Lookup = ma.Lookup(grant)

        def authenticate(self, _token: str | None) -> ma.Lookup:
            return self.found

        def sign_in(self) -> Any:
            class Provider:
                issuer = "https://sign-in.example.com"
                routes = ()

            return Provider()

        def grants(self) -> list[ma.Grant]:
            return [grant]

    store = SignedIn()
    hosted.srv.grants = store
    for _ in range(2):
        rpc(hosted.srv, "initialize", tok="x")
    store.found = revoked
    assert rpc(hosted.srv, "initialize", tok="x").status == 403
    rows = hosted.rows("alpha")
    assert [(r["outcome"], r.get("error"), r["person"]) for r in rows] == [
        ("ok", None, tag),
        ("refused", "rate_limited", tag),
        ("refused", "revoked", tag),
    ]
    assert "PRIYA" not in json.dumps(rows)


def test_a_log_that_cant_be_written_never_fails_a_call(hosted: Hosted) -> None:
    hosted.audit.path("alpha").mkdir()  # nothing can be appended to a folder
    (hosted.audit.path("alpha") / "x").touch()
    for _ in range(3):
        assert tool(hosted.srv, "alpha", "duet", "get", ref="pricing")["ok"] is True
    said = [line for line in hosted.lines if "audit log" in line]
    assert len(said) == 1 and "can't be written" in said[0]
    (hosted.audit.path("alpha") / "x").unlink()
    hosted.audit.path("alpha").rmdir()
    assert tool(hosted.srv, "alpha", "duet", "get", ref="pricing")["ok"] is True
    assert "written again" in hosted.lines[-1] and len(hosted.rows("alpha")) == 1


def test_a_log_is_capped_by_size(tmp_path: Path) -> None:
    audit = mcp_audit.CallAudit(tmp_path / "audit", max_bytes=2_000).open()
    for _ in range(200):
        audit.call("alpha", AGENT, "", "search", "ok", ms=5, results=3)
    assert sorted(p.name for p in audit.folder.iterdir()) == ["alpha.1.jsonl", "alpha.jsonl"]
    assert sum(p.stat().st_size for p in audit.folder.iterdir()) < 2 * 2_200


def test_an_audit_folder_someone_else_may_write_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "audit"
    folder.mkdir()
    folder.chmod(0o777)
    with pytest.raises(mcp_audit.AuditError, match="writable by its group or everyone"):
        mcp_audit.CallAudit(folder).open()
    (tmp_path / "file").touch()
    with pytest.raises(mcp_audit.AuditError, match="can't be written"):
        mcp_audit.CallAudit(tmp_path / "file" / "audit").open()


# ----- the commands -----------------------------------------------------------------------------------------------


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[ms.ScoutMCP]:
    seen: list[ms.ScoutMCP] = []

    class FakeServer:
        server_address = ("127.0.0.1", 9999)

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            pass

    def make(app_: ms.ScoutMCP, *_a: Any, **_kw: Any) -> FakeServer:
        seen.append(app_)
        return FakeServer()

    monkeypatch.setattr(ms, "make_server", make)
    for name in (ms.TOKENS_ENV, ms.INBOXES_ENV, mcp_audit.AUDIT_ENV, ma.ACCOUNTS_ENV):
        monkeypatch.delenv(name, raising=False)
    return seen


def test_mcp_serve_keeps_the_log_beside_the_accounts_file_or_where_it_is_told(
    hosted: Hosted, tmp_path: Path, served: list[ms.ScoutMCP]
) -> None:
    hosted.limit("bravo", requests_per_minute=10)
    base = ["mcp", "serve", "--accounts", str(hosted.file)]
    home = {"HOME": str(tmp_path)}
    result = runner.invoke(app, base, env=home)
    assert result.exit_code == 0, result.output
    assert f"each account's calls are logged in {tmp_path / 'audit'}" in result.stderr
    assert "limits: 120 requests a minute, 2 at once, 60 proposals an hour (alpha)" in result.stderr
    assert "limits: 10 requests a minute, 2 at once, 60 proposals an hour (bravo)" in result.stderr
    for args, env, folder in (
        ([], {mcp_audit.AUDIT_ENV: str(tmp_path / "env")}, "env"),
        (["--audit-dir", str(tmp_path / "flag")], {mcp_audit.AUDIT_ENV: str(tmp_path / "env")}, "flag"),
    ):
        result = runner.invoke(app, [*base, *args], env={**home, **env})
        assert result.exit_code == 0, result.output
        audit = served[-1].audit
        assert audit is not None and audit.folder == tmp_path / folder and audit.folder.is_dir()


def test_mcp_serve_refuses_an_audit_folder_an_accounts_owner_could_change(
    vaults: dict[str, Path], tmp_path: Path, served: list[ms.ScoutMCP]
) -> None:
    clone = make_clone(tmp_path, "alpha-duet")
    hosted = Hosted(vaults, tmp_path, alpha={"duet": clone})
    for folder in (vaults["bravo"] / ".scout-logs", clone / "audit"):
        result = runner.invoke(app, ["mcp", "serve", "--accounts", str(hosted.file), "--audit-dir", str(folder)])
        assert result.exit_code == 2 and "own files" in result.stderr, result.output
    (tmp_path / "file").touch()
    result = runner.invoke(
        app, ["mcp", "serve", "--accounts", str(hosted.file), "--audit-dir", str(tmp_path / "file" / "x")]
    )
    assert result.exit_code == 2 and "name another folder with --audit-dir" in result.stderr
    result = runner.invoke(app, ["mcp", "serve", "--audit-dir", str(tmp_path / "x")])
    assert result.exit_code == 2 and "goes with --accounts" in result.stderr
    assert served == []


def test_mcp_check_accounts_says_each_accounts_limits(hosted: Hosted) -> None:
    hosted.limit(calls_at_once=1)
    result = runner.invoke(app, ["mcp", "check-accounts", str(hosted.file)])
    assert "limits: 120 requests a minute, 1 at once, 60 proposals an hour (alpha, bravo)" in result.stdout
