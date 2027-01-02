"""``scout.kb.listing``: the listing a server keeps between searches, so a vault that is slow to list doesn't use up
a search's time. No test here measures seconds: a slow walk is one that waits for the test to let it go."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scout import mcp_server as ms
from scout.kb import agent_query as aq
from scout.kb import delegate_trust, listing, word_index
from scout.kb import read as kb_read
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.privacy import load_policy

OWNER_AGENT = "delegate:duet"  # profile: owner, and trusted
NARROWED = "delegate:codex"
ALL_GLOBS = [g for globs in aq.SCOPES.values() for g in globs]
CONFIG = """\
user:
  name: Alex
privacy:
  delegates:
    duet:
      profile: owner
    codex: {}
"""


def _note(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(vault: Path) -> None:
    """A delegate that isn't the owner's own agent reads what is committed."""
    identity = ["-c", "user.name=Alex", "-c", "user.email=alex@example.com", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "notes"]):
        subprocess.run(["git", "-C", str(vault), *identity, *args], check=True)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    root = tmp_path / "vault"
    _note(root, "scout-config.yaml", CONFIG)
    _note(root, "knowledge-base/projects/widget/widget.md", "# Widget\nthe needle project\n")
    _note(root, "knowledge-base/people/priya.md", "# Priya\nknows about the needle\n")
    _note(root, "knowledge-base/topics/pricing.md", "# Pricing\nno match\n")
    _note(root, "action-items/action-items-2026-11-01.md", "- needle task\n")
    # plumbing: left out of a listing unless a glob names it
    _note(root, ".scout-logs/run.md", "needle in a log\n")
    _note(root, "knowledge-base/.scout-logs/run.md", "needle in a nested log\n")
    delegate_trust.grant(root, "duet", {})
    return root


@pytest.fixture
def cache() -> listing.ListingCache:
    kept = listing.ListingCache(ALL_GLOBS)
    kept.fresh_wait = 30.0  # a loaded runner must not turn "waits for the new one" into "uses the old one"
    return kept


class Walks:
    """``all_labels``, counted, and held while :attr:`held` is set."""

    def __init__(self, real: Callable[..., Any]) -> None:
        self.real = real
        self.count = 0
        self.go = threading.Event()
        self.go.set()

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.count += 1
        assert self.go.wait(30)
        return self.real(*args, **kwargs)


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> Iterator[Walks]:
    counted = Walks(kb_read.all_labels)
    monkeypatch.setattr(kb_read, "all_labels", counted)
    yield counted
    counted.go.set()


def _search(
    vault: Path, cache: listing.ListingCache | None, reader: str = OWNER_AGENT, scope: str = "all", budget: float = 60.0
) -> aq.QueryResult:
    return aq.search(vault, reader, "needle", scope, 10, deadline=time.monotonic() + budget, listings=cache)


def _paths(result: aq.QueryResult) -> set[str]:
    return {row["path"] for row in result.results}


def _until(check: Callable[[], Any], timeout: float = 30.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end
        time.sleep(0.005)


def test_the_owner_agent_is_the_one_these_tests_mean(vault: Path) -> None:
    rule = load_policy(vault).delegate(OWNER_AGENT)
    assert rule is not None and rule.owner


@pytest.mark.parametrize("scope", list(aq.SCOPES))
def test_a_kept_listing_holds_what_a_listing_made_for_the_call_does(
    vault: Path, cache: listing.ListingCache, scope: str
) -> None:
    policy = load_policy(vault)
    kept = cache.newest(vault, policy)
    assert kept is not None
    assert kept.files(OWNER_AGENT, policy, aq.SCOPES[scope]) == kb_read.visible_files(
        vault, OWNER_AGENT, aq.SCOPES[scope]
    )


def test_a_search_answers_from_the_last_listing_while_the_vault_is_slow_to_list(
    vault: Path, cache: listing.ListingCache, walks: Walks
) -> None:
    first = _search(vault, cache)
    assert walks.count == 1 and first.extra["partial"] is False

    walks.go.clear()  # from here on, no walk finishes
    cache.fresh_wait = 0.0
    slow = _search(vault, cache)
    assert _paths(slow) == _paths(first) and slow.extra["partial"] is False
    assert slow.extra["searched_notes"] == slow.extra["notes_in_scope"]
    assert slow.extra["listing_age_s"] >= 0


def test_searches_while_a_walk_runs_start_no_other(vault: Path, cache: listing.ListingCache, walks: Walks) -> None:
    _search(vault, cache)
    walks.go.clear()
    cache.fresh_wait = 0.0
    for _ in range(3):
        _search(vault, cache)
    _until(lambda: walks.count == 2)
    assert walks.count == 2


def test_the_first_search_says_ask_again_and_the_next_one_finds_the_walk_done(
    vault: Path, cache: listing.ListingCache, walks: Walks
) -> None:
    walks.go.clear()
    with pytest.raises(aq.QueryError, match="still listing") as e:
        _search(vault, cache, budget=0.0)
    assert e.value.kind == "timed_out"
    walks.go.set()
    _until(lambda: not cache._walks)

    walks.go.clear()
    cache.fresh_wait = 0.0
    assert "knowledge-base/projects/widget/widget.md" in _paths(_search(vault, cache))


def test_a_vault_that_lists_in_time_is_searched_as_it_is_now(vault: Path, cache: listing.ListingCache) -> None:
    _search(vault, cache)
    _note(vault, "knowledge-base/topics/new.md", "# New\na needle added since\n")
    (vault / "knowledge-base/people/priya.md").unlink()
    paths = _paths(_search(vault, cache))
    assert "knowledge-base/topics/new.md" in paths and "knowledge-base/people/priya.md" not in paths


def test_a_note_changed_since_the_listing_is_shown_as_it_is_now(
    vault: Path, cache: listing.ListingCache, walks: Walks
) -> None:
    _search(vault, cache)
    walks.go.clear()
    cache.fresh_wait = 0.0
    _note(vault, "knowledge-base/people/priya.md", "---\nvisibility: private\n---\n# Priya\nknows about the needle\n")
    (vault / "knowledge-base/projects/widget/widget.md").unlink()
    rows = {row["path"]: row for row in _search(vault, cache).results}
    assert rows["knowledge-base/people/priya.md"]["private"] is True  # the label of its bytes now, not the listing's
    assert "knowledge-base/projects/widget/widget.md" not in rows


@pytest.mark.parametrize("reader", [NARROWED, "elsewhere"])
def test_only_the_owners_own_agent_gets_a_kept_listing_or_the_word_index(
    vault: Path, cache: listing.ListingCache, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    def never(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("a narrowed reader reached the kept listing or the word index")

    _commit(vault)
    monkeypatch.setattr(cache, "newest", never)
    monkeypatch.setattr(word_index, "search", never)
    assert "listing_age_s" not in _search(vault, cache, reader).extra


def test_taking_the_owners_trust_back_ends_the_kept_listing_at_once(vault: Path, cache: listing.ListingCache) -> None:
    _commit(vault)
    assert "listing_age_s" in _search(vault, cache).extra
    delegate_trust.revoke(vault, "duet", {})
    assert "listing_age_s" not in _search(vault, cache).extra


def test_a_listing_made_under_another_policy_is_never_used(
    vault: Path, cache: listing.ListingCache, walks: Walks
) -> None:
    _search(vault, cache)
    walks.go.clear()
    _note(vault, "scout-config.yaml", CONFIG + "  local_only_add:\n    - knowledge-base/people/**\n")
    with pytest.raises(aq.QueryError, match="still listing"):
        _search(vault, cache, budget=0.0)


def test_a_walk_under_the_old_policy_never_replaces_a_newer_listing(vault: Path, cache: listing.ListingCache) -> None:
    policy = load_policy(vault)
    assert cache.newest(vault, policy) is not None
    newest = cache._kept[str(vault.resolve())]
    cache._kept[str(vault.resolve())] = newer = listing.Listing(newest.labels, newest.policy, newest.at, walk=3)
    cache._run(vault.resolve(), policy, "an-older-policy", listing._Walk(2))
    assert cache._kept[str(vault.resolve())] is newer


def test_a_new_listing_replaces_the_last_one_after_the_clock_is_set_back(
    vault: Path, cache: listing.ListingCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = time.time
    with monkeypatch.context() as ahead:
        ahead.setattr(listing.time, "time", lambda: real() + 7200)
        _search(vault, cache)
    _note(vault, "knowledge-base/topics/new.md", "# New\na needle added since\n")
    assert "knowledge-base/topics/new.md" in _paths(_search(vault, cache))


def test_a_listing_past_its_age_is_waited_for_again(vault: Path, cache: listing.ListingCache, walks: Walks) -> None:
    _search(vault, cache)
    walks.go.clear()
    cache.max_age = -1.0
    with pytest.raises(aq.QueryError, match="still listing"):
        _search(vault, cache, budget=0.0)


def test_a_walk_that_fails_leaves_the_search_to_list_the_vault_itself(
    vault: Path, cache: listing.ListingCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines: list[str] = []
    cache.log = lines.append
    real = kb_read.all_labels

    def broken(*args: Any, **kwargs: Any) -> Any:
        if threading.current_thread().name == "scout-listing":
            raise RuntimeError("a path nobody should see")
        return real(*args, **kwargs)

    monkeypatch.setattr(kb_read, "all_labels", broken)
    out = _search(vault, cache)
    assert "knowledge-base/people/priya.md" in _paths(out) and "listing_age_s" not in out.extra
    _until(lambda: lines)
    assert lines[0].startswith("couldn't list the vault (RuntimeError) in ") and "nobody" not in lines[0]


def test_without_a_server_a_search_lists_the_vault_itself(vault: Path, walks: Walks) -> None:
    out = _search(vault, None)
    assert walks.count == 1 and "listing_age_s" not in out.extra


def test_the_server_keeps_a_listing_and_logs_each_walk(vault: Path, walks: Walks) -> None:
    lines: list[str] = []
    server = ms.ScoutMCP(vault, ms.TokenStore.parse(f"duet {ms.token_hash('t')}", "test"), {}, log=lines.append)
    server.listings.fresh_wait = 30.0
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
    message["params"] = {"name": "search", "arguments": {"query": "needle", "scope": "all"}}

    def ask() -> dict[str, Any]:
        body = json.dumps(message).encode()
        reply = server.handle("POST", ms.ENDPOINT, {"Authorization": "Bearer t"}, body)
        found: dict[str, Any] = reply.body["result"]["structuredContent"]
        return found

    first = ask()
    assert first["ok"] is True and first["listing_age_s"] >= 0
    _until(lambda: any(line.startswith("listed the vault in ") for line in lines))
    walk = next(line for line in lines if line.startswith("listed the vault in "))
    assert " index=" in walk or "(index=" in walk  # why a walk was slow is still in the log
    call = next(line for line in lines if line.startswith("call search duet"))
    assert "listing=new" in call and "needle" not in call and "knowledge-base" not in walk

    walks.go.clear()
    server.listings.fresh_wait = 0.0
    assert ask()["results"] == first["results"]
    _until(lambda: sum(line.startswith("call search duet") for line in lines) == 2)
    assert "listing=kept" in [line for line in lines if line.startswith("call search duet")][-1]
