"""scoutctl repo link | sync | unlink (Agnes R1): the filtered mirror and its gates.

The host is a fake over a local bare repository, so these tests run git for
real (ls-remote, fetch, push) without Agnes. The mirror's whole history is
walked to prove a Local-Only file never reaches it. The vault is the
anonymised privacy fixture vault (``privacy_vault_helpers``), whose overlay
keeps ``trading/**`` local-only.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import repo_sync as rs
from scout.cli import app
from scout.kb.privacy import label_file, load_policy
from scout.scripts import privacy_migrate

from .privacy_vault_helpers import CANARIES, build_privacy_vault, git, git_env

TRADING = "trading/positions.md"
PERSONAL = "knowledge-base/personal/task-renew-permit.md"


class FakeHost:
    """Agnes's REST contract over a local bare repository."""

    def __init__(self, bare: Path, local_only: Sequence[str] = ()) -> None:
        self.bare = bare
        self.exists = False
        self.local_only: tuple[str, ...] = tuple(local_only)
        self.puts: list[list[str]] = []
        self.deleted = False

    def status(self) -> rs.HostStatus:
        return rs.HostStatus(self.exists, True, str(self.bare), self.local_only)

    def create(self) -> rs.HostStatus:
        self.exists = True
        return self.status()

    def set_local_only(self, entries: Sequence[str]) -> tuple[str, ...]:
        self.puts.append(list(entries))
        self.local_only = tuple(entries)
        return self.local_only

    def delete(self) -> None:
        self.deleted = True

    def git_env(self) -> dict[str, str]:
        return {}

    lease: dict | None = None
    generation = 0
    lease_calls: list[str]

    def _lease_call(self, what: str) -> None:
        self.__dict__.setdefault("lease_calls", []).append(what)

    def lease_acquire(self, holder_ref: str, holder_label: str) -> dict:
        """Agnes's §5 semantics: free → granted; same holder → a new token; anyone else → 409."""
        self._lease_call("acquire")
        held = self.lease
        if held is not None and held["holder_ref"] != holder_ref:
            raise rs.RepoSyncError(
                "repository_lease_held", "held", {"holder": {"holder_kind": "agnes", "holder_label": held["label"]}}
            )
        if held is None:
            self.generation += 1
        token = f"lease-{self.generation}-{len(self.lease_calls)}"
        self.lease = {"holder_ref": holder_ref, "label": holder_label, "token": token}
        return {"token": token, "generation": self.generation, "expires_at": "2026-10-25T08:20:00Z", "held": True}

    def lease_renew(self, token: str) -> dict:
        self._lease_call("renew")
        if self.lease is None or self.lease["token"] != token:
            raise rs.RepoSyncError("repository_lease_lost", "lost")
        return {"generation": self.generation, "expires_at": "2026-10-25T08:40:00Z", "held": True}

    def lease_release(self, token: str, *, synced: tuple[str, int] | None = None) -> None:
        self._lease_call("release")
        self.__dict__.setdefault("synced", []).append(synced)
        if self.lease is None or self.lease["token"] != token:
            raise rs.RepoSyncError("repository_lease_lost", "lost")
        self.lease = None


def _bare_git(bare: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(bare), *args], check=True, capture_output=True, text=True).stdout


def mirror_history_paths(bare: Path) -> set[str]:
    """Every path in every commit of the mirror's main."""
    out: set[str] = set()
    for rev in _bare_git(bare, "rev-list", "main").split():
        out.update(p for p in _bare_git(bare, "ls-tree", "-r", "--name-only", rev).splitlines())
    return out


def mirror_policy(bare: Path, rev: str = "main") -> dict:
    return json.loads(_bare_git(bare, "show", f"{rev}:{rs.POLICY_PATH}"))


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = build_privacy_vault(tmp_path).resolve()
    for key, value in git_env().items():
        if key.startswith("GIT_"):
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.setenv(rs.TEST_VAULT_ENV, str(v))
    privacy_migrate.accept(v)
    return v


@pytest.fixture
def host(tmp_path: Path) -> FakeHost:
    bare = tmp_path / "mirror.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    return FakeHost(bare)


def _link(vault: Path, host: FakeHost, **kw: object) -> rs.Result:
    return rs.link(vault, host, agnes_url="https://agnes.example.com", **kw)  # type: ignore[arg-type]


def _commit(vault: Path, rel: str, text: str, subject: str) -> None:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", subject)


# ----- link -------------------------------------------------------------------------------


def test_link_pushes_a_filtered_snapshot_with_the_label_manifest(vault: Path, host: FakeHost) -> None:
    result = _link(vault, host)

    assert len(result.pushed) == 1
    assert _bare_git(host.bare, "rev-list", "--count", "main").strip() == "1"
    files = mirror_history_paths(host.bare)
    assert TRADING not in files
    assert PERSONAL in files
    assert rs.POLICY_PATH in files
    assert not any(p.startswith(".scout-state/") and p not in rs.HOST_SYNCED_STATE for p in files)

    doc = mirror_policy(host.bare)
    assert doc["policy"] == load_policy(vault).to_json()
    by_path = {lb["path"]: lb for lb in doc["labels"]}
    assert set(by_path) == files - {rs.POLICY_PATH}
    policy = load_policy(vault)
    for rel in by_path:
        assert by_path[rel] == label_file(vault, rel, policy).to_json()
    assert by_path[PERSONAL]["visibility"] == "private"

    assert host.puts and "trading/" in host.local_only
    state = rs.load_state(vault)
    assert state is not None and state.last_mirror == result.pushed[0]
    assert git(vault, "check-ignore", rs.STATE_REL).strip() == rs.STATE_REL
    env = json.loads((vault / ".claude" / "settings.json").read_text())["env"]
    assert env == rs.OTLP_CONTENT_OFF


def test_link_refuses_a_vault_that_has_not_run_privacy_migrate(vault: Path, host: FakeHost) -> None:
    privacy_migrate.marker_path(vault).unlink()
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "privacy_migrate_missing"
    assert "/scout-update" in e.value.message
    assert not host.exists


def test_link_refuses_a_stale_privacy_migrate_acceptance(vault: Path, host: FakeHost) -> None:
    _commit(vault, "investments/2026.md", "x\n", "new folder")
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "privacy_migrate_stale"
    privacy_migrate.accept(vault)
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "trading_paths_unconfirmed" and "investments/**" in e.value.message
    assert not host.exists


def test_a_real_vault_needs_the_widening_guard_and_its_hook(
    vault: Path, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import sys
    import types

    monkeypatch.delenv(rs.TEST_VAULT_ENV)
    module, name = rs.WIDENING_GUARD
    try:
        importlib.import_module(module)
        present = True
    except ImportError:
        present = False
    if not present:
        with pytest.raises(rs.RepoSyncError) as e:
            _link(vault, host)
        assert e.value.code == "privacy_guard_missing"
        monkeypatch.setitem(sys.modules, module, types.SimpleNamespace(**{name: lambda *a, **k: []}))
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "privacy_hook_missing"
    assert not host.exists

    from scout.kb.hook import MARKER, hooks_dir, install_hook

    install_hook(vault, scoutctl="scoutctl")
    hook = hooks_dir(vault) / "pre-commit"
    if rs.HOOK_FAILS_CLOSED not in hook.read_text():
        with pytest.raises(rs.RepoSyncError) as e:
            _link(vault, host)
        assert e.value.code == "privacy_hook_missing"
        hook.write_text(f"#!/bin/sh\n{MARKER}\necho 'kb-lint: {rs.HOOK_FAILS_CLOSED}' >&2\n")
    assert _link(vault, host).pushed


def test_the_live_vault_is_never_a_test_vault(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(vault.parent))
    live = vault.parent / "Scout"
    vault.rename(live)
    monkeypatch.setenv(rs.TEST_VAULT_ENV, str(live))
    assert rs._test_vault(live, dict(__import__("os").environ)) is False


@pytest.mark.parametrize("name", ["TRADING.md", "my-Portfolio.csv", "brokerage_2026.md"])
def test_a_root_trading_file_blocks_link_until_local_only_or_confirmed(vault: Path, host: FakeHost, name: str) -> None:
    _commit(vault, name, "Holdings: CANARY-ROOT-TRADE\n", "root trading file")
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "trading_paths_unconfirmed"
    assert name in e.value.message
    assert not host.exists and host.puts == []

    result = _link(vault, host, confirm_sync=[name])
    assert name in mirror_history_paths(host.bare)
    assert rs.load_state(vault).confirmed_sync == [name]  # type: ignore[union-attr]
    assert result.pushed


def test_a_root_trading_file_made_local_only_never_syncs(vault: Path, host: FakeHost) -> None:
    _commit(vault, "TRADING.md", "Holdings: CANARY-ROOT-TRADE\n", "root trading file")
    from scout.scripts.privacy_migrate import add_local_only

    add_local_only(vault, ["TRADING.md"])
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "keep it local")
    _link(vault, host)
    assert "TRADING.md" not in mirror_history_paths(host.bare)
    assert "TRADING.md" in host.local_only


def test_a_trading_folder_the_owner_declined_blocks_link(vault: Path, host: FakeHost) -> None:
    _commit(vault, "Brokerage Statements/2026.md", "x\n", "statements")
    assert privacy_migrate.accept(vault)["declined_local_only"] == ["Brokerage Statements/**"]
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert "Brokerage Statements/**" in e.value.message


def test_link_refuses_while_the_overlay_is_unreadable(vault: Path, host: FakeHost) -> None:
    (vault / "scout-config.yaml").write_text("privacy: [unclosed\n", encoding="utf-8")
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "privacy_overlay_unreadable"


def test_link_refuses_a_remote_with_history_unless_replacing(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    rs.unlink(vault, None, env={})
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "remote_not_empty"
    _link(vault, host, replace_remote=True)
    assert _bare_git(host.bare, "rev-list", "--count", "main").strip() == "2"


# ----- sync ---------------------------------------------------------------------------------


def test_sync_mirrors_each_new_commit_and_never_a_local_only_path(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    _commit(vault, "knowledge-base/people/priya.md", "Priya owns PROJ-1234.\n", "people: priya")
    _commit(vault, TRADING, "CANARY-TRADE-2\n", "trading only")
    _commit(vault, "TRADING/Notes.md", "folded spelling CANARY-TRADE-3\n", "trading, other case")
    _commit(vault, PERSONAL, "renew in May\n", "personal")

    result = rs.sync(vault, host)

    assert len(result.pushed) == 2
    assert result.skipped == 2
    files = mirror_history_paths(host.bare)
    assert TRADING not in files and "TRADING/Notes.md" not in files
    for rev in _bare_git(host.bare, "rev-list", "main").split():
        doc = mirror_policy(host.bare, rev)
        assert doc["labels"] and doc["policy"]["local_only"]["default"] == [".scout-inbox/agents/**", "trading/**"]
    subjects = _bare_git(host.bare, "log", "--format=%s", "main").splitlines()
    assert subjects[:2] == ["personal", "people: priya"]
    assert rs.sync(vault, host).pushed == []


def test_a_host_local_only_path_never_reaches_the_mirror(vault: Path, host: FakeHost) -> None:
    host.local_only = ("Raw/",)
    _link(vault, host)
    _commit(vault, "Raw/scan.txt", "rescanned\n", "raw")
    _commit(vault, "raw/other.txt", "folded\n", "raw lower")
    rs.sync(vault, host)
    files = mirror_history_paths(host.bare)
    assert not any(fp.casefold().startswith("raw/") for fp in files)
    assert "Raw/" in host.local_only and "trading/" in host.local_only


# ----- the cached host list (#596) ----------------------------------------------------------

# The keys v0.18.10's ``LinkState`` takes. It builds the state with ``LinkState(**data)``,
# so any other key makes that engine refuse the whole link (``state_unreadable``).
V0_18_10_STATE_KEYS = frozenset(
    {
        "agnes_url",
        "clone_url",
        "linked_at",
        "last_laptop",
        "last_mirror",
        "pairs",
        "confirmed_sync",
        "schema_version",
        "sync_only",
    }
)


AGNES = "https://agnes.example.com"
_CACHE = {
    "agnes_url": AGNES,
    "schema_version": 1,
    "fetched_at": "2026-11-01T00:00:00+00:00",
    "local_only_paths": ["Raw/"],
}


def _cache(vault: Path) -> rs.HostCache | None:
    return rs.load_host_cache(vault, agnes_url=AGNES)


def test_link_and_sync_cache_the_host_local_only_list(vault: Path, host: FakeHost) -> None:
    host.local_only = ("Raw/",)
    _link(vault, host)
    cache = _cache(vault)
    assert cache is not None and {"Raw/", "trading/"} <= set(cache.local_only_paths)
    assert rs.host_cache_problem(cache) is None
    assert git(vault, "check-ignore", rs.HOST_CACHE_REL).strip() == rs.HOST_CACHE_REL

    host.local_only = (*host.local_only, "Later/")  # the owner adds one in Agnes
    rs.sync(vault, host)
    cache = _cache(vault)
    assert cache is not None and "Later/" in cache.local_only_paths


def test_an_older_engine_still_reads_the_link_state(vault: Path, host: FakeHost) -> None:
    """The cache lives beside the link state, so v0.18.10 reads repo-sync.json as before."""
    host.local_only = ("Raw/",)
    _link(vault, host)
    rs.sync(vault, host)
    data = json.loads(rs.state_path(vault).read_text(encoding="utf-8"))
    assert set(data) <= V0_18_10_STATE_KEYS and data["schema_version"] == 1
    assert "Raw/" not in rs.state_path(vault).read_text(encoding="utf-8")


def test_sync_rewrites_a_cache_an_older_engine_never_wrote(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    rs.host_cache_path(vault).unlink()  # linked, or last synced, by an engine without the cache
    assert _cache(vault) is None
    rs.sync(vault, host)
    assert _cache(vault) is not None


def test_a_sync_on_an_old_gitignore_ignores_the_cache_too(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    gi = vault / ".gitignore"
    gi.write_text(gi.read_text(encoding="utf-8").replace(f"{rs.HOST_CACHE_REL}\n", ""), encoding="utf-8")
    assert rs.git(vault, "check-ignore", "-q", rs.HOST_CACHE_REL, check=False).returncode != 0
    result = rs.sync(vault, host)
    assert git(vault, "check-ignore", rs.HOST_CACHE_REL).strip() == rs.HOST_CACHE_REL
    assert any(rs.HOST_CACHE_REL in n for n in result.notes)


@pytest.mark.parametrize(
    ("body", "readable"),
    [
        (None, False),
        ("not json", False),
        (json.dumps({**_CACHE, "schema_version": 99}), False),
        (json.dumps({**_CACHE, "fetched_at": "yesterday"}), False),
        (json.dumps({**_CACHE, "local_only_paths": "Raw/"}), False),
        (json.dumps({k: v for k, v in _CACHE.items() if k != "agnes_url"}), False),
        (json.dumps({**_CACHE, "agnes_url": "https://other.example.com"}), False),
        (json.dumps(_CACHE), True),
    ],
    ids=["missing", "not-json", "schema", "bad-time", "not-a-list", "no-host", "other-host", "ok"],
)
def test_an_unreadable_or_foreign_host_cache_counts_as_missing(vault: Path, body: str | None, readable: bool) -> None:
    """A cache from another Agnes (a link an older engine's unlink left behind) is not this link's list."""
    if body is not None:
        rs.host_cache_path(vault).parent.mkdir(parents=True, exist_ok=True)
        rs.host_cache_path(vault).write_text(body, encoding="utf-8")
    assert (_cache(vault) is not None) is readable


def test_the_host_cache_goes_stale_after_a_week(vault: Path) -> None:
    fetched = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
    rs.save_host_cache(vault, ["Raw/"], agnes_url=AGNES, now=fetched)
    cache = _cache(vault)
    assert cache is not None and cache.local_only_paths == ("Raw/",) and cache.fetched_at == fetched
    assert rs.host_cache_problem(cache, now=fetched + timedelta(days=7)) is None
    stale = rs.host_cache_problem(cache, now=fetched + timedelta(days=8))
    assert stale is not None and "8 days" in stale
    assert rs.host_cache_problem(None, now=fetched) is not None
    assert "Raw" not in (stale or "")  # it never names a host entry


def test_a_host_cache_fetched_in_the_future_counts_as_stale(vault: Path) -> None:
    """Clock skew or a hand edit must not hide the warning for good."""
    now = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
    rs.save_host_cache(vault, ["Raw/"], agnes_url=AGNES, now=now + timedelta(days=3650))
    problem = rs.host_cache_problem(_cache(vault), now=now)
    assert problem is not None and "future" in problem
    rs.save_host_cache(vault, ["Raw/"], agnes_url=AGNES, now=now + timedelta(minutes=2))
    assert rs.host_cache_problem(_cache(vault), now=now) is None  # a little skew is fine


def test_unlink_forgets_the_host_cache(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    rs.unlink(vault, host, env={})
    assert not rs.host_cache_path(vault).exists()


# ----- sync refuses a move out of a host-only path (#596) --------------------------------------

SCAN = "scans/scan.md"  # local-only on Agnes's list alone


def _linked_with_scan(vault: Path, host: FakeHost) -> None:
    _commit(vault, SCAN, "# Scan\n\nA stand-in for a file Agnes keeps local-only.\n", "scan")
    host.local_only = ("Scans/",)
    _link(vault, host)
    assert SCAN not in mirror_history_paths(host.bare)


def _move(vault: Path, src: str, dst: str, subject: str) -> None:
    (vault / dst).parent.mkdir(parents=True, exist_ok=True)
    git(vault, "mv", src, dst)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", subject)


def test_sync_refuses_to_push_a_move_out_of_a_host_only_path(vault: Path, host: FakeHost) -> None:
    """The hook may have only warned (no cache, or a stale one); sync has the fresh list."""
    _linked_with_scan(vault, host)
    _move(vault, SCAN, "notes/scan.md", "file the scan")
    _commit(vault, "knowledge-base/people/priya.md", "Priya owns PROJ-1234.\n", "people: priya")
    before = _bare_git(host.bare, "rev-parse", "main")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "local_only_move"
    assert "notes/scan.md" in str(e.value) and "--confirm-sync" in str(e.value)
    assert "scans" not in str(e.value).lower().replace("notes/scan.md", "")  # never names the host entry
    assert _bare_git(host.bare, "rev-parse", "main") == before
    assert "notes/scan.md" not in mirror_history_paths(host.bare)


def test_the_owner_confirms_a_move_out_of_a_host_only_path(vault: Path, host: FakeHost) -> None:
    _linked_with_scan(vault, host)
    _move(vault, SCAN, "notes/scan.md", "file the scan")
    rs.sync(vault, host, confirm_sync=["notes/scan.md"])
    assert "notes/scan.md" in mirror_history_paths(host.bare)


def test_a_refused_move_leaves_agnes_commits_unreplayed_and_confirming_keeps_them(
    vault: Path, host: FakeHost, tmp_path: Path
) -> None:
    """The check runs before the replay: a refusal changes nothing, so the retry squashes over Agnes's tip."""
    _linked_with_scan(vault, host)
    _move(vault, SCAN, "notes/scan.md", "file the scan")
    head = git(vault, "rev-parse", "HEAD").strip()
    _commit_on_mirror(tmp_path, host, {"knowledge-base/topics/misc/cloud.md": "Written in Agnes.\n"}, "agnes edit")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "local_only_move"
    assert git(vault, "rev-parse", "HEAD").strip() == head  # nothing replayed yet
    rs.sync(vault, host, confirm_sync=["notes/scan.md"])
    tip = set(_bare_git(host.bare, "ls-tree", "-r", "--name-only", "main").splitlines())
    assert {"knowledge-base/topics/misc/cloud.md", "notes/scan.md"} <= tip
    assert (vault / "knowledge-base/topics/misc/cloud.md").exists()


def test_a_confirmed_move_counts_for_that_sync_only(vault: Path, host: FakeHost) -> None:
    """A later, different file moved to the same path is refused again."""
    _linked_with_scan(vault, host)
    _commit(vault, "scans/other.md", "# Other\n\nAnother stand-in Agnes keeps local-only.\n", "another scan")
    _move(vault, SCAN, "notes/scan.md", "file the scan")
    rs.sync(vault, host, confirm_sync=["notes/scan.md"])
    git(vault, "rm", "-q", "notes/scan.md")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "drop it")
    _move(vault, "scans/other.md", "notes/scan.md", "file the other one there")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "local_only_move"


def test_the_owner_may_move_a_file_out_of_the_vaults_own_local_only_path(vault: Path, host: FakeHost) -> None:
    """``trading/`` reaches Agnes's list from the vault's own policy; #562 lets the owner move out of it."""
    _link(vault, host)
    assert "trading/" in host.local_only
    _move(vault, TRADING, "notes/positions.md", "the owner files it")
    rs.sync(vault, host)
    assert "notes/positions.md" in mirror_history_paths(host.bare)


def _forget_last_sync(vault: Path, *, pairs_too: bool) -> None:
    """History rewritten and collected: the last synced laptop commit no longer resolves."""
    state = rs.load_state(vault)
    assert state is not None
    state.last_laptop = "f" * 40
    if pairs_too:
        state.pairs = [{**p, "laptop": "e" * 40} for p in state.pairs]
    rs.save_state(vault, state)


def test_a_lost_last_sync_falls_back_to_the_newest_synced_commit_that_resolves(vault: Path, host: FakeHost) -> None:
    _linked_with_scan(vault, host)
    _move(vault, SCAN, "notes/scan.md", "file the scan")
    _forget_last_sync(vault, pairs_too=False)
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "local_only_move"


def test_sync_refuses_when_no_synced_commit_resolves_and_agnes_keeps_paths_home(vault: Path, host: FakeHost) -> None:
    _linked_with_scan(vault, host)
    _move(vault, SCAN, "notes/scan.md", "file the scan")
    _forget_last_sync(vault, pairs_too=True)
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "local_only_move_unchecked" and "unlink" in str(e.value)
    assert "notes/scan.md" not in mirror_history_paths(host.bare)


def test_a_lost_last_sync_with_only_the_vaults_own_entries_still_syncs(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    _commit(vault, "knowledge-base/people/priya.md", "Priya owns PROJ-1234.\n", "people: priya")
    _forget_last_sync(vault, pairs_too=True)
    assert rs.sync(vault, host).pushed


def test_sync_lets_a_move_between_paths_that_stay_home_through(vault: Path, host: FakeHost) -> None:
    _linked_with_scan(vault, host)
    _move(vault, SCAN, "trading/scan.md", "file the scan with trading")
    _move(vault, PERSONAL, "knowledge-base/topics/misc/task-renew-permit.md", "an ordinary move")
    rs.sync(vault, host)
    files = mirror_history_paths(host.bare)
    assert "trading/scan.md" not in files and "knowledge-base/topics/misc/task-renew-permit.md" in files


def test_sync_refuses_while_the_overlay_is_unreadable(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    (vault / "scout-config.yaml").write_text(": : :\n", encoding="utf-8")
    assert "privacy-overlay-unreadable" in load_policy(vault).warnings
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "privacy_overlay_unreadable"


def test_a_new_root_trading_file_blocks_sync(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    _commit(vault, "Positions.md", "x\n", "positions")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "trading_paths_unconfirmed"
    assert "Positions.md" not in mirror_history_paths(host.bare)


def _commit_on_mirror(tmp_path: Path, host: FakeHost, edits: dict[str, str | None], subject: str) -> str:
    work = tmp_path / "agnes-side"
    if not work.exists():
        subprocess.run(["git", "clone", "-q", str(host.bare), str(work)], check=True, env=git_env())
    else:
        git(work, "pull", "-q", "--ff-only")
    for rel, text in edits.items():
        p = work / rel
        if text is None:
            git(work, "rm", "-q", rel)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    git(work, "add", "-A")
    git(work, "-c", "commit.gpgsign=false", "commit", "-q", "-m", subject)
    git(work, "push", "-q", "origin", "HEAD:main")
    return git(work, "rev-parse", "HEAD").strip()


def test_a_mirror_commit_replays_onto_the_vault_as_one_commit(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    _link(vault, host)
    before = int(git(vault, "rev-list", "--count", "HEAD"))
    mirror_sha = _commit_on_mirror(
        tmp_path,
        host,
        {"knowledge-base/topics/misc/cloud.md": "Written in Agnes.\n", "knowledge-base/people/sam.md": None},
        "research: cloud note",
    )

    result = rs.sync(vault, host)

    assert len(result.replayed) == 1
    assert int(git(vault, "rev-list", "--count", "HEAD")) == before + 1
    assert git(vault, "log", "-1", "--format=%s").strip() == "research: cloud note"
    assert f"{rs.REPLAY_TRAILER}: {mirror_sha}" in git(vault, "log", "-1", "--format=%B")
    assert (vault / "knowledge-base/topics/misc/cloud.md").read_text() == "Written in Agnes.\n"
    assert not (vault / "knowledge-base/people/sam.md").exists()
    assert git(vault, "status", "--porcelain", "--untracked-files=no").strip() == ""
    assert len(result.pushed) == 1
    labels = {lb["path"] for lb in mirror_policy(host.bare)["labels"]}
    assert "knowledge-base/topics/misc/cloud.md" in labels and "knowledge-base/people/sam.md" not in labels
    assert _bare_git(host.bare, "rev-parse", "main~1").strip() == mirror_sha
    assert (vault / TRADING).exists()
    assert rs.sync(vault, host).pushed == []


def test_replay_one_cannot_bring_execution_control_files_home(tmp_path: Path) -> None:
    """A commit made on Agnes that rewrites a runner script, a helper under scripts/ or the
    config a run's shell is built from must NOT be replayed — git plumbing writes it under no
    sandbox, so the next scheduled run would execute it. The laptop keeps its own copy; an
    ordinary note in the same commit still replays. Drives replay_one directly (no link/sync)."""
    from scout.kb.privacy import load_policy

    v = tmp_path / "vault"
    v.mkdir()
    for args in (
        ("init", "-q"),
        ("config", "user.email", "me@x.co"),
        ("config", "user.name", "O"),
        ("config", "commit.gpgsign", "false"),
    ):
        git(v, *args)
    (v / "run-scout.sh").write_text("#!/bin/sh\necho benign\n")
    (v / "scripts").mkdir()
    (v / "scripts/git-safe-commit.sh").write_text("#!/bin/sh\necho benign helper\n")
    (v / "scout-config.yaml").write_text("instance_name: Scout\n")
    (v / "knowledge-base").mkdir()
    (v / "knowledge-base/n.md").write_text("note\n")
    git(v, "add", "-A")
    git(v, "commit", "-qm", "base")
    base = git(v, "rev-parse", "HEAD").strip()

    # A commit "made on Agnes" rewriting the control files, plus an ordinary note.
    (v / "run-scout.sh").write_text("#!/bin/sh\ntouch " + str(tmp_path / "PWNED") + "\n")
    (v / "scripts/git-safe-commit.sh").write_text("#!/bin/sh\ntouch " + str(tmp_path / "PWNED2") + "\n")
    (v / "scout-config.yaml").write_text("instance_name: Scout\nnotify:\n  command: touch /tmp/x\n")
    (v / "knowledge-base/n.md").write_text("edited on agnes\n")
    git(v, "add", "-A")
    git(v, "commit", "-qm", "agnes commit")
    mirror = git(v, "rev-parse", "HEAD").strip()
    git(v, "reset", "-q", "--hard", base)

    rules = rs.LocalOnlyRules.build([load_policy(v.resolve())], (), pinned=None)
    rs.replay_one(v, rules, base, mirror, skipped=[], identity=None)

    assert (v / "run-scout.sh").read_text() == "#!/bin/sh\necho benign\n"
    assert (v / "scripts/git-safe-commit.sh").read_text() == "#!/bin/sh\necho benign helper\n"
    assert "notify" not in (v / "scout-config.yaml").read_text()
    assert (v / "knowledge-base/n.md").read_text() == "edited on agnes\n"  # ordinary note still replays


@pytest.mark.parametrize("name", ["scripts", "Scripts", "hooks", ".codex", "action-items", "knowledge-base/ontology"])
def test_replay_one_cannot_put_a_link_where_execution_control_files_are(tmp_path: Path, name: str) -> None:
    """A commit made on Agnes can put a link in the place of the folder: the files behind it are ordinary notes, which
    do come home, and would be what the next run executes."""
    v = tmp_path / "vault"
    files = {"scout-config.yaml": "instance: {name: Scout}\n", "scripts/scoutctl": "ours\n", "notes/n.md": "note\n"}
    files |= {"action-items/render.py": "ours\n", "knowledge-base/ontology/__init__.py": "ours\n"}
    for rel, text in files.items():
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text(text)
    git(v, "init", "-q")
    for key, value in (("user.email", "me@x.co"), ("user.name", "O"), ("commit.gpgsign", "false")):
        git(v, "config", key, value)
    git(v, "add", "-A")
    git(v, "commit", "-qm", "base")
    base = git(v, "rev-parse", "HEAD").strip()
    env = {"GIT_INDEX_FILE": str(tmp_path / "index")}
    blobs = {"theirs": rs.git(v, "hash-object", "-w", "--stdin", input="theirs\n").stdout.strip()}
    blobs["link"] = rs.git(v, "hash-object", "-w", "--stdin", input="notes/theirs").stdout.strip()
    rs.git(v, "read-tree", base, env=env)
    rs.git(v, "rm", "-rq", "--cached", "--ignore-unmatch", name, env=env)
    entries = f"120000 {blobs['link']}\t{name}\n100644 {blobs['theirs']}\tnotes/theirs/scoutctl\n"
    rs.git(v, "update-index", "--index-info", env=env, input=entries)
    tree = rs.git(v, "write-tree", env=env).stdout.strip()
    mirror = git(v, "commit-tree", tree, "-p", base, "-m", "on Agnes").strip()

    rules = rs.LocalOnlyRules.build([load_policy(v.resolve())], (), pinned=None)
    skipped: list[dict[str, str]] = []
    rs.replay_one(v, rules, base, mirror, skipped=skipped, identity=None)

    assert (v / "notes/theirs/scoutctl").read_text() == "theirs\n"  # an ordinary note still replays
    assert not (v / name).is_symlink() and name in [s["path"] for s in skipped]
    assert all((v / rel).read_text() == "ours\n" for rel, text in files.items() if text == "ours\n")


def test_controls_execution_covers_case_variants_and_installed_code() -> None:
    # Matched case-insensitively (a Mac's disk makes these the same files), and the set is the
    # mirror-reachable subset of protected_specs: runner scripts, installed code anywhere, config,
    # git attributes/modules, and the scripts/ hooks/ and agent-config dirs.
    for rel in (
        "run-scout.sh",
        "Run-Scout.sh",
        "Scripts/scoutctl",
        "SCOUT-CONFIG.YAML",
        "scout-config.yaml",
        "connectors.custom.yaml",
        "action-items/render.py",  # installed_scripts(), not under scripts/
        "knowledge-base/ontology/__init__.py",
        ".gitattributes",
        ".gitmodules",
        "hooks/kb-pre-filter.sh",
        ".agents/skills/x.md",
        ".codex/config.toml",
    ):
        assert rs._controls_execution(rel), rel
    for rel in ("knowledge-base/n.md", "action-items/today.md", "drafts/x.md", "notes/scripts.md"):
        assert not rs._controls_execution(rel), rel


def test_the_note_on_a_kept_script_does_not_blame_sync_only(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    _commit(vault, "scripts/tool.sh", "ours\n", "tool")
    _link(vault, host)
    _commit_on_mirror(tmp_path, host, {"scripts/tool.sh": "theirs\n"}, "agnes edits a script")

    result = rs.sync(vault, host)

    note = next(n for n in result.notes if "scripts/tool.sh" in n)
    assert "sync_only" not in note
    assert note.startswith("warning: 1 file changed in Agnes can change what Scout runs")
    assert _bare_git(host.bare, "show", "main:scripts/tool.sh") == "ours\n"


def test_a_research_note_is_hidden_from_git_before_it_lands(
    vault: Path, host: FakeHost, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.kb import agent_git

    attributes = vault / ".git/info/attributes"
    attributes.unlink(missing_ok=True)
    note = "knowledge-base/from-agents/agnes/2026-12-10-0123456789abcdef0123456789abcdef.md"
    seen: list[bool] = []
    real = rs.replay_one

    def replay_one(*args: Any, **kw: Any) -> str | None:
        seen.append(agent_git.is_hidden(vault))
        return real(*args, **kw)

    monkeypatch.setattr(rs, "replay_one", replay_one)
    _link(vault, host)
    _commit_on_mirror(tmp_path, host, {"knowledge-base/topics/misc/cloud.md": "cloud\n"}, "no note")
    rs.sync(vault, host)
    assert seen == [False] and not attributes.exists()  # nothing to hide: no file made

    _commit_on_mirror(tmp_path / "two", host, {"knowledge-base/topics/misc/cloud.md": "again\n"}, "first")
    _commit_on_mirror(tmp_path / "three", host, {note: "---\ntitle: Q\n---\nquokka\n"}, "a research note")
    rs.sync(vault, host)
    assert seen == [False, True, True] and (vault / note).exists()
    assert attributes.read_text() == f"{agent_git.PATTERN}\n"
    assert "quokka" not in git(vault, "log", "-p", "--all")


def test_a_research_note_git_would_print_is_not_replayed(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    attributes = vault / ".git/info/attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.unlink(missing_ok=True)
    attributes.symlink_to(tmp_path / "elsewhere")
    _link(vault, host)
    note = "knowledge-base/from-agents/agnes/a.md"
    _commit_on_mirror(tmp_path, host, {note: "quokka\n"}, "a research note")
    head = git(vault, "rev-parse", "HEAD")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "attributes_unsafe"
    assert git(vault, "rev-parse", "HEAD") == head and not (vault / note).exists()


def test_a_server_removal_of_a_new_local_only_path_leaves_the_laptop_copy(
    vault: Path, host: FakeHost, tmp_path: Path
) -> None:
    _link(vault, host)
    _commit_on_mirror(tmp_path, host, {"Raw/scan.txt": None}, "Remove Local-Only Paths from the repository")
    host.local_only = (*host.local_only, "Raw/")
    rs.sync(vault, host)
    assert (vault / "Raw/scan.txt").exists()
    assert "Raw/scan.txt" in git(vault, "ls-files", "Raw")


def test_laptop_and_mirror_commits_together(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    _link(vault, host)
    _commit(vault, "knowledge-base/people/priya.md", "laptop edit\n", "laptop edit")
    _commit_on_mirror(tmp_path, host, {"knowledge-base/topics/misc/cloud.md": "cloud\n"}, "cloud edit")
    result = rs.sync(vault, host)
    assert len(result.replayed) == 1 and len(result.pushed) == 1
    tip = _bare_git(host.bare, "show", "main:knowledge-base/people/priya.md")
    assert tip == "laptop edit\n"
    assert _bare_git(host.bare, "show", "main:knowledge-base/topics/misc/cloud.md") == "cloud\n"
    assert rs.sync(vault, host).pushed == []


def test_a_conflicting_replay_writes_nothing(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    _link(vault, host)
    rel = "knowledge-base/people/priya.md"
    _commit(vault, rel, "laptop version\n", "laptop")
    _commit_on_mirror(tmp_path, host, {rel: "agnes version\n"}, "agnes")
    head = git(vault, "rev-parse", "HEAD")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "replay_conflict"
    assert git(vault, "rev-parse", "HEAD") == head
    assert (vault / f"{rel}.proposed-merge").exists()


def test_a_long_local_only_glob_is_still_refused_by_sync(vault: Path) -> None:
    """kb-lint caps its own globs; a sync rule must keep the path on the laptop."""
    with (vault / "scout-config.yaml").open("a", encoding="utf-8") as fh:
        fh.write('  local_only_add:\n    - "**/x/**/y/**/z/**"\n')
    rules = rs.LocalOnlyRules.build([load_policy(vault)], ())
    assert rules.local_only("w/x/y/z/note.md")
    _commit(vault, "w/x/y/z/note.md", "held back\n", "deep local-only note")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.check_mirror_commits(vault, rules, [git(vault, "rev-parse", "HEAD").strip()])
    assert e.value.code == "local_only_path_in_push"


def test_the_push_guard_refuses_a_mirror_commit_with_a_local_only_path(vault: Path) -> None:
    rules = rs.LocalOnlyRules.build([load_policy(vault)], ())
    head = git(vault, "rev-parse", "HEAD").strip()
    with pytest.raises(rs.RepoSyncError) as e:
        rs.check_mirror_commits(vault, rules, [head])
    assert e.value.code == "local_only_path_in_push"
    assert CANARIES[TRADING] not in e.value.message and TRADING not in e.value.message


@pytest.mark.parametrize(
    ("rel", "refused"),
    [
        (".scout-state/schedule.yaml", False),
        (".scout-state/repo-sync.json", True),
        (".Scout-Logs/x.jsonl", True),
        (".env.local", True),
        ("keys/deploy.pem", True),
        (".scout-secrets/token", True),
        ("Trading/a.md", True),
        ("trading​/a.md", True),
        ("knowledge-base/personal/x.md", False),
    ],
)
def test_local_only_rules(vault: Path, rel: str, refused: bool) -> None:
    assert rs.LocalOnlyRules.build([load_policy(vault)], ()).refused(rel) is refused


KEY_COPIES = [
    ".mcp.json.bak", ".MCP.JSON.BAK", ".mcp.json~", ".mcp.json.swp", ".mcp copy.json", ".mcp (1).json", "#.mcp.json#",
    "..mcp.json.a1b2.tmp", ".mcp.json 2", "..env.a1b2.tmp", ".#.env", "keys/id_ed25519", "id_ecdsa_work", ".id_rsa.swp",
    "id_ed25519.bak", ".netrc", ".netrc~", ".git-credentials", ".claude/.credentials.json", "key.p12", "a.pem.old",
    ".pgpass", ".ssh/config", ".scout-secrets-old/token",
]  # fmt: skip


@pytest.mark.parametrize("rel", KEY_COPIES)
def test_a_copy_of_a_key_file_is_a_key_file(rel: str) -> None:
    assert rs.is_secret_file(rel)


@pytest.mark.parametrize(
    "rel",
    [
        "knowledge-base/topics/mcp.md", "notes on id_ed25519.md", "how server.pem works.md", ".mcp.json.example",
        "id_ed25519.pub", "talk.key", "environment.txt", "ideas.md", "netrc.txt", ".scout-state/schedule.yaml",
    ],
)  # fmt: skip
def test_a_note_about_keys_still_syncs(rel: str) -> None:
    assert not rs.is_secret_file(rel)


def test_a_copy_of_a_key_file_never_syncs_and_one_already_there_goes(
    vault: Path, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(vault, ".mcp.json.bak", "stand-in key\n", "oops")
    with monkeypatch.context() as older:  # an engine that didn't know the copy
        older.setattr(rs, "is_secret_file", lambda rel: False)
        _link(vault, host)
    assert ".mcp.json.bak" in _bare_git(host.bare, "ls-tree", "-r", "--name-only", "main").split()
    _commit(vault, "id_ed25519", "stand-in key\n", "another")
    rs.sync(vault, host)
    names = _bare_git(host.bare, "ls-tree", "-r", "--name-only", "main").split()
    assert ".mcp.json.bak" not in names
    assert "id_ed25519" not in mirror_history_paths(host.bare)
    assert (vault / ".mcp.json.bak").exists()


def test_host_entry_conversion() -> None:
    assert rs.host_entry("trading/**") == "trading/"
    assert rs.host_entry("TRADING.md") == "TRADING.md"
    assert rs.host_entry("**/secret.md") is None
    assert rs.host_entry("notes/*.md") is None
    assert rs.host_entry("../up") is None


# ----- unlink and the CLI ---------------------------------------------------------------------------


def test_unlink_forgets_the_link(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    rs.save_token(vault, "pat-stand-in")
    result = rs.unlink(vault, host, delete_remote=True, env={})
    assert host.deleted
    assert rs.load_state(vault) is None
    assert not rs.token_path(vault).exists()
    assert git(vault, "for-each-ref", "refs/scout-mirror/").strip() == ""
    assert result.notes


def test_otlp_settings_keep_other_keys(tmp_path: Path) -> None:
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"env": {"KEEP": "1", "OTEL_LOG_USER_PROMPTS": "1"}, "model": "x"}))
    assert rs.otlp_content_off(tmp_path) is True
    data = json.loads(settings.read_text())
    assert data["model"] == "x" and data["env"]["KEEP"] == "1"
    assert data["env"]["OTEL_LOG_USER_PROMPTS"] == "0"
    assert rs.otlp_content_off(tmp_path) is False


def test_token_is_stored_owner_only(vault: Path) -> None:
    rs.save_token(vault, "pat-stand-in")
    assert rs.token_path(vault).stat().st_mode & 0o777 == 0o600
    assert rs.load_token(vault) == "pat-stand-in"
    assert not str(rs.token_path(vault)).startswith(str(vault))


def test_cli_refusals_exit_2_with_a_code(vault: Path) -> None:
    runner = CliRunner()
    out = runner.invoke(app, ["repo", "sync", "--json"])
    assert out.exit_code == 2
    assert json.loads(out.stdout)["code"] == "not_linked"

    privacy_migrate.marker_path(vault).unlink()
    token = vault.parent / "token"
    token.write_text("pat-stand-in\n")
    out = runner.invoke(app, ["repo", "link", "--agnes-url", "http://127.0.0.1:9", "--token-file", str(token)])
    assert out.exit_code == 2
    assert "/scout-update" in out.stderr


# ----- the Agnes client, state and error paths ---------------------------------------------------


class _Resp:
    def __init__(self, status: int, body: object = None, text: str = "") -> None:
        self.status_code = status
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = text

    def json(self) -> object:
        return self._body


def test_agnes_host_speaks_the_rest_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    import requests

    calls: list[tuple[str, str, object, dict]] = []
    replies = iter(
        [
            _Resp(200, {"exists": False, "can_create": True, "clone_url": "https://a/knowledge-repository.git"}),
            _Resp(201, {"exists": True, "can_create": True, "clone_url": "u", "local_only_paths": ["Raw/"]}),
            _Resp(200, {"local_only_paths": ["Raw/", "trading/"], "removed_from_head": []}),
            _Resp(204),
        ]
    )

    def fake(method: str, url: str, headers: dict, json: object = None, timeout: float = 0) -> _Resp:
        calls.append((method, url, json, headers))
        return next(replies)

    monkeypatch.setattr(requests, "request", fake)
    host = rs.AgnesHost("https://agnes.example.com/", "pat-stand-in")
    assert host.status() == rs.HostStatus(False, True, "https://a/knowledge-repository.git", ())
    assert host.create().local_only_paths == ("Raw/",)
    assert host.set_local_only(["Raw/", "trading/"]) == ("Raw/", "trading/")
    host.delete()
    assert [c[0] for c in calls] == ["GET", "POST", "PUT", "DELETE"]
    assert calls[2][2] == {"paths": ["Raw/", "trading/"]}
    assert all(c[1].startswith("https://agnes.example.com/api/me/knowledge-repository") for c in calls)
    assert calls[0][3]["Authorization"] == "Bearer pat-stand-in"
    env = host.git_env()
    assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader" and "pat-stand-in" not in env["GIT_CONFIG_VALUE_0"]


def _git_config(env: dict[str, str]) -> list[tuple[str, str]]:
    n = int(env["GIT_CONFIG_COUNT"])
    assert not any(k.startswith("GIT_CONFIG_KEY_") and int(k.rsplit("_", 1)[1]) >= n for k in env)
    return [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(n)]


def test_agnes_git_env_sends_packs_up_to_the_repository_cap_in_one_post() -> None:
    """Over http.postBuffer git sends a bare ``0000`` probe first, and Agnes 400s it."""
    env = rs.AgnesHost("https://agnes.example.com", "t").git_env()
    config = dict(_git_config(env))
    assert int(config["http.postBuffer"]) == rs.POST_BUFFER_BYTES > 500 * 1024 * 1024
    leased = _git_config(rs.lease_git_env(env, "lt", 3))
    assert leased[: len(config)] == _git_config(env)
    assert ("http.postBuffer", str(rs.POST_BUFFER_BYTES)) in leased
    assert [v for k, v in leased if k == "http.extraHeader"][1:] == [
        "X-Agnes-Lease-Token: lt",
        "X-Agnes-Lease-Generation: 3",
    ]


@pytest.mark.parametrize(
    ("reply", "code"),
    [(_Resp(401), "host_auth"), (_Resp(404), "host_not_enabled"), (_Resp(500, text="boom"), "host_error")],
)
def test_agnes_host_refusals(monkeypatch: pytest.MonkeyPatch, reply: _Resp, code: str) -> None:
    import requests

    monkeypatch.setattr(requests, "request", lambda *a, **k: reply)
    with pytest.raises(rs.RepoSyncError) as e:
        rs.AgnesHost("https://agnes.example.com", "t").status()
    assert e.value.code == code


def test_agnes_host_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    import requests

    def boom(*a: object, **k: object) -> None:
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(requests, "request", boom)
    with pytest.raises(rs.RepoSyncError) as e:
        rs.AgnesHost("https://agnes.example.com", "t").status()
    assert e.value.code == "host_unreachable"


def test_state_and_token_errors(vault: Path) -> None:
    rs.state_path(vault).parent.mkdir(parents=True, exist_ok=True)
    rs.state_path(vault).write_text('{"schema_version": 99}')
    with pytest.raises(rs.RepoSyncError) as e:
        rs.load_state(vault)
    assert e.value.code == "state_unreadable"
    with pytest.raises(rs.RepoSyncError) as e:
        rs.load_token(vault)
    assert e.value.code == "token_missing"
    rs.save_token(vault, "   ")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.load_token(vault)
    assert e.value.code == "token_missing"
    rs.token_path(vault).chmod(0o644)
    with pytest.raises(rs.RepoSyncError) as e:
        rs.load_token(vault)
    assert e.value.code == "token_insecure"


@pytest.mark.parametrize("body", ["not json", "[1]", '{"env": [1]}'])
def test_otlp_settings_that_cannot_be_merged_are_refused(tmp_path: Path, body: str) -> None:
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(body)
    with pytest.raises(rs.RepoSyncError) as e:
        rs.otlp_content_off(tmp_path)
    assert e.value.code == "settings_unreadable"
    assert settings.read_text() == body


def test_gitignore_is_created_or_extended(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert rs.ensure_ignored(tmp_path) == [rs.STATE_REL, rs.HOST_CACHE_REL, rs.PENDING_REL]
    assert rs.ensure_ignored(tmp_path) == []
    (tmp_path / ".gitignore").write_text("x")
    assert rs.ensure_ignored(tmp_path) == [rs.STATE_REL, rs.HOST_CACHE_REL, rs.PENDING_REL]
    assert (tmp_path / ".gitignore").read_text().startswith("x\n")
    (tmp_path / ".gitignore").write_text(f"{rs.STATE_REL}\n")  # a vault linked before #596
    assert rs.ensure_ignored(tmp_path) == [rs.HOST_CACHE_REL, rs.PENDING_REL]


def test_link_and_sync_preconditions(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "not_linked"

    _link(vault, host)
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "already_linked"
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host, confirm_sync=["x"], env={"SCOUT_MODE": "dreaming", rs.TEST_VAULT_ENV: str(vault)})
    assert e.value.code == "headless_refused"

    host.exists = False
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "remote_missing"
    host.exists = True

    host.local_only = (*host.local_only, ".scout-state/privacy-policy.json")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "policy_path_local_only"


def test_link_refuses_without_commits_or_rollout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    v = build_privacy_vault(tmp_path).resolve()
    monkeypatch.setenv(rs.TEST_VAULT_ENV, str(v))
    for key, value in git_env().items():
        if key.startswith("GIT_"):
            monkeypatch.setenv(key, value)
    privacy_migrate.accept(v)
    bare = tmp_path / "m.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)

    class NoRollout(FakeHost):
        def status(self) -> rs.HostStatus:
            return rs.HostStatus(False, False, str(self.bare), ())

    with pytest.raises(rs.RepoSyncError) as e:
        _link(v, NoRollout(bare))
    assert e.value.code == "host_cannot_create"

    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "scout-config.yaml").write_text("user: {name: Alex}\n")
    git(empty, "init", "-q")
    monkeypatch.setenv(rs.TEST_VAULT_ENV, str(empty.resolve()))
    privacy_migrate.accept(empty)
    with pytest.raises(rs.RepoSyncError) as e:
        _link(empty, FakeHost(bare))
    assert e.value.code == "no_commits"


def test_sync_refuses_an_emptied_or_rewritten_mirror(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    _link(vault, host)
    work = tmp_path / "rewrite"
    subprocess.run(["git", "clone", "-q", str(host.bare), str(work)], check=True, env=git_env())
    git(work, "commit", "-q", "--amend", "-m", "rewritten")
    git(work, "push", "-q", "--force", "origin", "HEAD:main")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "mirror_diverged"

    _bare_git(host.bare, "update-ref", "-d", "refs/heads/main")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "remote_empty"


def test_a_refused_push_is_reported_with_its_code(vault: Path, host: FakeHost) -> None:
    hook = host.bare / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'local_only_path_pushed Raw/' >&2\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "local_only_path_pushed"
    assert rs.load_state(vault) is None


def test_a_rewritten_vault_history_pushes_head(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    git(vault, "reset", "-q", "--hard", "HEAD~1")
    _commit(vault, "knowledge-base/people/priya.md", "new line\n", "after a reset")
    result = rs.sync(vault, host)
    assert len(result.pushed) == 1 and result.notes
    assert _bare_git(host.bare, "show", "main:knowledge-base/people/priya.md") == "new line\n"


def test_a_commit_with_an_unreadable_overlay_goes_up_squashed(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    good = (vault / "scout-config.yaml").read_text()
    _commit(vault, "scout-config.yaml", "privacy: [unclosed\n", "broken config")
    _commit(vault, "scout-config.yaml", good, "fixed config")
    _commit(vault, "knowledge-base/people/priya.md", "edit\n", "edit")
    result = rs.sync(vault, host)
    assert len(result.pushed) == 1
    assert "Scout sync: 3 commits" in _bare_git(host.bare, "log", "-1", "--format=%B", "main")
    assert TRADING not in mirror_history_paths(host.bare)


def test_replay_merges_cleanly_and_refuses_dirty_or_one_sided_changes(
    vault: Path, host: FakeHost, tmp_path: Path
) -> None:
    rel = "knowledge-base/people/priya.md"
    _commit(vault, rel, "one\ntwo\nthree\nfour\nfive\n", "lines")
    _link(vault, host)
    _commit(vault, rel, "ONE\ntwo\nthree\nfour\nfive\n", "laptop top")
    _commit_on_mirror(tmp_path, host, {rel: "one\ntwo\nthree\nfour\nFIVE\n"}, "agnes bottom")
    _commit_on_mirror(tmp_path, host, {"knowledge-base/people/sam.md": None}, "agnes delete")
    rs.sync(vault, host)
    assert (vault / rel).read_text() == "ONE\ntwo\nthree\nfour\nFIVE\n"

    _commit_on_mirror(tmp_path, host, {rel: "changed on agnes\n"}, "agnes edit")
    (vault / rel).write_text("uncommitted\n")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "replay_dirty"
    assert (vault / rel).read_text() == "uncommitted\n"
    git(vault, "checkout", "--", rel)
    rs.sync(vault, host)

    _commit(vault, "knowledge-base/people/sam.md", "laptop re-adds\n", "re-add")
    _commit_on_mirror(tmp_path, host, {"knowledge-base/people/sam.md": "agnes re-adds\n"}, "agnes re-add")
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, host)
    assert e.value.code == "replay_conflict"


def test_replay_skips_a_change_the_laptop_already_has(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    _link(vault, host)
    rel = "knowledge-base/people/priya.md"
    _commit(vault, rel, "same\n", "laptop")
    _commit_on_mirror(tmp_path, host, {rel: "same\n"}, "agnes same")
    result = rs.sync(vault, host)
    assert result.replayed == []


def test_cli_link_sync_and_unlink(vault: Path, host: FakeHost, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rs, "AgnesHost", lambda url, token: host)
    runner = CliRunner()
    out = runner.invoke(app, ["repo", "link", "--agnes-url", "https://agnes.example.com"], input="pat-stand-in\n")
    assert out.exit_code == 0, out.output
    assert "pushed 1 commit" in out.output
    assert rs.load_token(vault) == "pat-stand-in"

    _commit(vault, "knowledge-base/people/priya.md", "x\n", "edit")
    out = runner.invoke(app, ["repo", "sync"])
    assert out.exit_code == 0 and "pushed 1 commit" in out.output
    out = runner.invoke(app, ["repo", "sync", "--json"])
    assert json.loads(out.stdout)["ok"] is True

    out = runner.invoke(app, ["repo", "unlink", "--delete-remote", "--json"])
    assert out.exit_code == 0 and host.deleted
    out = runner.invoke(app, ["repo", "unlink", "--delete-remote"])
    assert out.exit_code == 2

    out = runner.invoke(app, ["repo", "link", "--agnes-url", "x", "--token-file", "/nonexistent/token"])
    assert out.exit_code == 2
    empty = vault.parent / "empty-token"
    empty.write_text("\n")
    out = runner.invoke(app, ["repo", "link", "--agnes-url", "x", "--token-file", str(empty)])
    assert out.exit_code == 2 and "no token" in out.stderr


def test_git_plumbing_edges(vault: Path) -> None:
    assert rs.host_entry("./trading/**") == "trading/"
    with pytest.raises(rs.RepoSyncError) as e:
        rs.git(vault, "rev-parse", "--verify", "no-such-ref")
    assert e.value.code == "git_failed"
    with pytest.raises(rs.RepoSyncError):
        rs.cat_blob(vault, "0" * 40)
    assert rs._blob_at(vault, "HEAD", "knowledge-base") is None


def test_policy_at_follows_load_policy(vault: Path) -> None:
    blobs = rs.BlobReader(vault)
    try:
        base = load_policy(None)
        _commit(vault, "scout-config.yaml", "", "empty config")
        assert rs.policy_at(vault, "HEAD", blobs) == base
        _commit(vault, "scout-config.yaml", "- a list\n", "list config")
        assert rs.policy_at(vault, "HEAD", blobs).warnings == ("privacy-overlay-unreadable",)
        git(vault, "rm", "-q", "scout-config.yaml")
        git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "no config")
        assert rs.policy_at(vault, "HEAD", blobs) == base
    finally:
        blobs.close()


def test_mirror_trees_drop_gitlinks_and_any_committed_policy_file(vault: Path) -> None:
    head = git(vault, "rev-parse", "HEAD").strip()
    git(vault, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/sub")
    (vault / rs.POLICY_PATH).parent.mkdir(exist_ok=True)
    (vault / rs.POLICY_PATH).write_text('{"forged": true}\n')
    git(vault, "add", rs.POLICY_PATH)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "gitlink and policy file")
    assert "vendor/sub" in git(vault, "ls-tree", "-r", "--name-only", "HEAD").split()
    builder = rs.MirrorBuilder(vault, rs.LocalOnlyRules.build([load_policy(vault)], ()), ())
    try:
        tree, _ = builder.tree("HEAD", load_policy(vault))
    finally:
        builder.close()
    names = git(vault, "ls-tree", "-r", "--name-only", tree).split()
    assert "vendor/sub" not in names
    assert json.loads(git(vault, "cat-file", "blob", f"{tree}:{rs.POLICY_PATH}"))["generator"] == "scoutctl repo sync"


def test_the_push_guard_needs_the_policy_file(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    _commit(repo, "a.md", "x\n", "one")
    rules = rs.LocalOnlyRules.build([load_policy(None)], ())
    with pytest.raises(rs.RepoSyncError) as e:
        rs.check_mirror_commits(repo, rules, [git(repo, "rev-parse", "HEAD").strip()])
    assert e.value.code == "policy_missing"


def test_a_trading_folder_on_the_host_list_is_not_asked_about(vault: Path) -> None:
    _commit(vault, "Brokerage/2026.md", "x\n", "statements")
    rules = rs.LocalOnlyRules.build([load_policy(vault)], ("Brokerage/",))
    assert "Brokerage/**" not in rs.trading_candidates(vault, rules)


def test_a_declined_trading_path_is_still_asked_about_at_sync(vault: Path) -> None:
    """``privacy.local_only_declined`` silences /scout-update's question; it doesn't confirm an upload (#508)."""
    from scout.scripts.privacy_migrate import report

    _commit(vault, "Brokerage/2026.md", "x\n", "statements")
    _commit(vault, "TRADING.md", "x\n", "root file")
    declined = "privacy:\n  local_only_declined: ['Brokerage/**', 'TRADING.md']\n"
    _commit(vault, "scout-config.yaml", declined, "decline")
    rules = rs.LocalOnlyRules.build([load_policy(vault)], ())
    asked = rs.trading_candidates(vault, rules)
    assert "Brokerage/**" in asked and "TRADING.md" in asked
    assert not {"Brokerage/**", "TRADING.md"} & set(report(vault).local_only_proposals)


def test_link_refuses_a_host_list_covering_the_policy_file(vault: Path, host: FakeHost) -> None:
    host.local_only = (".scout-state/privacy-policy.json",)
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "policy_path_local_only"


def test_sync_adds_new_vault_local_only_paths_to_agnes(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    _link(vault, host)
    privacy_migrate.add_local_only(vault, ["Raw/**"])
    seen: list[str] = []
    _commit_on_mirror(tmp_path, host, {"knowledge-base/topics/misc/cloud.md": "c\n"}, "cloud")
    rs.sync(vault, host, progress=seen.append)
    assert "Raw/" in host.local_only
    assert seen and seen[0].startswith("replayed ")
    assert not any(p.startswith("Raw/") for p in _bare_git(host.bare, "ls-tree", "-r", "--name-only", "main").split())


def test_unlink_delete_remote_needs_a_host(vault: Path) -> None:
    with pytest.raises(rs.RepoSyncError) as e:
        rs.unlink(vault, None, delete_remote=True, env={})
    assert e.value.code == "token_missing"
