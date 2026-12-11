"""The changes map's per-commit cache (#938): what it keeps, where, and that a cached read answers as uncached."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from scout.changes import commit_cache, scan
from scout.changes.commit_cache import MISSING, CommitCache, code_fingerprint
from scout.changes.inline import inline_comments
from scout.changes.scan import derive, known_name_status, name_status, name_statuses
from scout.changes.store import owner_dir, vault_key

# --- the file ---------------------------------------------------------------------------------------------------------


def test_a_vault_without_a_cache_opens_empty(tmp_path):
    cache = CommitCache.open(tmp_path, {})
    assert cache.path == owner_dir({}) / "commit-cache" / f"{vault_key(tmp_path)}.json"
    assert cache.get("derive", "x") is MISSING


def test_saved_entries_read_back_from_a_private_file_in_the_owner_store(tmp_path):
    cache = CommitCache.open(tmp_path, {})
    cache.put("derive", "a:-", None)
    cache.put("inline", "b", True)
    assert cache.save()
    assert stat.S_IMODE(cache.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(cache.path.parent.stat().st_mode) == 0o700
    again = CommitCache.open(tmp_path, {})
    assert again.get("derive", "a:-") is None
    assert again.get("inline", "b") is True
    assert again.get("inline", "c") is MISSING


def test_nothing_new_writes_nothing(tmp_path):
    cache = CommitCache.open(tmp_path, {})
    assert cache.save()
    assert not cache.path.exists()
    cache.put("inline", "b", True)
    assert cache.save()
    stamp = cache.path.stat().st_mtime_ns
    cache.put("inline", "b", True)  # the same value: not a change
    assert cache.save()
    assert cache.path.stat().st_mtime_ns == stamp


@pytest.mark.parametrize(
    "doc",
    [
        "not json",
        json.dumps([1, 2]),
        json.dumps({"schema": 99, "code": "x", "entries": {}}),
        json.dumps({"schema": commit_cache.SCHEMA, "code": "other code", "entries": {"inline": {"b": True}}}),
        json.dumps({"schema": commit_cache.SCHEMA, "code": "@", "entries": []}),
    ],
)
def test_a_file_from_other_code_or_unreadable_is_an_empty_cache(tmp_path, doc):
    path = CommitCache.open(tmp_path, {}).path
    path.parent.mkdir(parents=True)
    path.write_text(doc.replace('"@"', json.dumps(code_fingerprint())))
    cache = CommitCache.open(tmp_path, {})
    assert cache.path == path
    assert cache.get("inline", "b") is MISSING


def test_entries_of_the_wrong_shape_are_dropped(tmp_path):
    path = CommitCache.open(tmp_path, {}).path
    path.parent.mkdir(parents=True)
    entries = {"inline": {"b": True}, "derive": ["not", "a", "bucket"]}
    path.write_text(json.dumps({"schema": commit_cache.SCHEMA, "code": code_fingerprint(), "entries": entries}))
    cache = CommitCache.open(tmp_path, {})
    assert cache.get("inline", "b") is True
    assert cache.get("derive", "not") is MISSING


def test_past_the_cap_the_oldest_writes_go_first(tmp_path, monkeypatch):
    monkeypatch.setattr(commit_cache, "MAX_ENTRIES", 2)
    cache = CommitCache.open(tmp_path, {})
    for key in ("a", "b", "c"):
        cache.put("inline", key, True)
    cache.put("inline", "a", False)  # rewritten: now the newest
    assert cache.save()
    again = CommitCache.open(tmp_path, {})
    assert [again.get("inline", k) for k in ("a", "b", "c")] == [False, MISSING, True]


def test_no_home_is_a_cache_that_keeps_nothing(tmp_path, monkeypatch):
    def no_home(env):
        raise ValueError("no home")

    monkeypatch.setattr(commit_cache.store, "owner_dir", no_home)
    cache = CommitCache.open(tmp_path, {})
    assert cache.path is None
    cache.put("inline", "b", True)
    assert cache.save() is False


def test_a_store_that_cant_be_written_is_not_an_error(tmp_path):
    cache = CommitCache(tmp_path / "a-file" / "cache.json")
    (tmp_path / "a-file").write_text("")  # the folder is a file
    cache.put("inline", "b", True)
    assert cache.save() is False
    locked = tmp_path / "locked"
    locked.mkdir()
    cache = CommitCache(locked / "cache.json")
    cache.put("inline", "b", True)
    locked.chmod(0o500)
    try:
        assert cache.save() is False
        assert list(locked.iterdir()) == []  # no temp file left behind
    finally:
        locked.chmod(0o700)


def test_the_fingerprint_follows_the_changes_engine_source(monkeypatch):
    first = code_fingerprint()
    assert code_fingerprint() == first  # worked out once
    monkeypatch.setattr(commit_cache, "_fingerprint", None)
    monkeypatch.setattr(commit_cache, "_SOURCES", (*commit_cache._SOURCES, "no-such-module.py"))
    assert code_fingerprint() != first


# --- reads that use it ------------------------------------------------------------------------------------------------


def _git(repo: Path, *args: str, date: str = "2026-11-20T09:00:00+00:00") -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    out = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Alex", "-c", "user.email=alex@example.com", *args],
        check=True,
        capture_output=True,
        env=env,
    )
    return out.stdout.decode().strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Root, edit, rename, delete, an empty commit and a merge: the shapes ``diff-tree`` prints differently."""
    v = tmp_path / "Scout"
    v.mkdir()
    _git(v, "init", "-q", "-b", "main")
    (v / "SKILL.md").write_text("# Scout\n\n- one\n")
    (v / "notes.md").write_text("a note\n" * 20)
    _git(v, "add", "-A")
    _git(v, "commit", "-q", "-m", "init")
    (v / "SKILL.md").write_text("# Scout\n\n- one\n- two\n")
    _git(v, "commit", "-q", "-am", "dreaming [2026-11-20]: tune the brain", date="2026-11-20T10:00:00+00:00")
    _git(v, "mv", "notes.md", "renamed.md")
    _git(v, "commit", "-q", "-m", "consolidation [2026-11-20]: move a note", date="2026-11-20T11:00:00+00:00")
    _git(v, "commit", "-q", "--allow-empty", "-m", "nothing", date="2026-11-20T12:00:00+00:00")
    _git(v, "checkout", "-q", "-b", "side")
    (v / "side.md").write_text("//==<< Alex: look at this\n")
    _git(v, "add", "-A")
    _git(v, "commit", "-q", "-m", "notes: a comment", date="2026-11-20T13:00:00+00:00")
    _git(v, "checkout", "-q", "main")
    _git(v, "rm", "-q", "renamed.md")
    _git(v, "commit", "-q", "-m", "drop a note", date="2026-11-20T14:00:00+00:00")
    _git(v, "merge", "-q", "--no-ff", "-m", "merge side", "side", date="2026-11-20T15:00:00+00:00")
    return v


def _all(repo: Path) -> list[str]:
    return _git(repo, "rev-list", "--all").split()


def test_one_batch_answers_as_a_call_per_commit(repo):
    shas = _all(repo)
    each = {sha: name_status(repo, sha) for sha in shas}
    assert name_statuses(repo, [*shas, "not-a-sha"]) == each
    assert any(status.startswith("R") for got in each.values() for status, _ in got or [])
    assert [] in each.values()  # the empty commit and the merge


def test_a_cached_batch_reads_no_git(repo, monkeypatch):
    shas = _all(repo)
    cache = CommitCache.open(repo, {})
    first = name_statuses(repo, shas, cache)
    monkeypatch.setattr(scan, "_git_bytes", lambda *a, **k: pytest.fail("git read"))
    assert name_statuses(repo, shas, cache) == first


def test_a_sha_that_is_not_a_readable_commit_is_left_to_name_status(repo):
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    first = _all(repo)[0]
    got = name_statuses(repo, ["0" * 40, tree, first], CommitCache.open(repo, {}))
    assert got == {first: name_status(repo, first)}
    assert name_status(repo, "0" * 40) is None


def test_known_name_status_answers_without_git(repo, monkeypatch):
    sha = _all(repo)[0]
    known = {sha: [("M", ("x.md",))]}
    with known_name_status(repo, known):
        monkeypatch.setattr(scan, "_git_bytes", lambda *a, **k: pytest.fail("git read"))
        assert name_status(repo, sha) == [("M", ("x.md",))]


def _rows(got):
    return {sha: (None if change is None else change.to_row()) for sha, change in (got or {}).items()}


def test_derive_cached_answers_as_uncached_cold_and_warm(repo):
    shas = [*_all(repo), "f" * 40, "nope"]
    want = _rows(derive(repo, shas))
    cache = CommitCache.open(repo, {})
    assert _rows(derive(repo, shas, cache=cache)) == want
    assert _rows(derive(repo, shas, cache=cache)) == want
    assert any(v is not None for v in want.values())


def test_derive_reworks_a_cached_row_it_cant_read(repo):
    shas = _all(repo)
    want = _rows(derive(repo, shas))
    cache = CommitCache.open(repo, {})
    derive(repo, shas, cache=cache)
    for key in list(cache._data["derive"]):
        cache._data["derive"][key] = {"not": "a row"}
    assert _rows(derive(repo, shas, cache=cache)) == want


def test_derive_of_a_sha_that_names_a_tree_answers_as_uncached(repo):
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    shas = [*_all(repo), tree]
    assert _rows(derive(repo, shas, cache=CommitCache.open(repo, {}))) == _rows(derive(repo, shas))


def test_a_result_worked_out_while_git_failed_is_never_kept(repo, monkeypatch):
    real = scan._change_from_commit

    def failing(*args, **kwargs):
        scan._failures += 1  # a git call behind this row failed
        return real(*args, **kwargs)

    monkeypatch.setattr(scan, "_change_from_commit", failing)
    cache = CommitCache.open(repo, {})
    derive(repo, _all(repo), cache=cache)
    merges = {sha for sha in _all(repo) if len(_git(repo, "rev-list", "--parents", "-n1", sha).split()) > 2}
    assert {key.split(":")[0] for key in cache._data.get("derive", {})} <= merges  # merges never reach that call


def test_inline_comments_cached_answer_as_uncached(repo):
    from datetime import UTC, datetime, timedelta

    since, now = datetime(2026, 11, 19, tzinfo=UTC), datetime(2026, 11, 21, tzinfo=UTC)
    want = inline_comments(repo, since=since, now=now)
    assert [s.ref for s in want]
    cache = CommitCache.open(repo, {})
    assert inline_comments(repo, since=since, now=now, cache=cache) == want
    assert inline_comments(repo, since=since, now=now, cache=cache) == want
    assert inline_comments(repo, since=now - timedelta(hours=1), now=now, cache=cache) == []


def test_a_marker_check_worked_out_while_git_failed_is_never_kept(repo, monkeypatch):
    from datetime import UTC, datetime

    from scout.changes import inline

    real = inline._git_timed

    def failing(vault, *args):
        if "--no-walk=unsorted" in args:
            scan._failures += 1  # the diff read failed somewhere
        return real(vault, *args)

    monkeypatch.setattr(inline, "_git_timed", failing)
    cache = CommitCache.open(repo, {})
    since, now = datetime(2026, 11, 19, tzinfo=UTC), datetime(2026, 11, 21, tzinfo=UTC)
    assert inline_comments(repo, since=since, now=now, cache=cache)
    assert cache._data.get("inline", {}) == {}


def test_what_a_read_used_outlives_what_it_did_not(tmp_path, monkeypatch):
    monkeypatch.setattr(commit_cache, "MAX_ENTRIES", 3)
    cache = CommitCache.open(tmp_path, {})
    for key in ("a", "b", "c"):
        cache.put("inline", key, True)
    assert cache.save()
    again = CommitCache.open(tmp_path, {})
    assert again.get("inline", "a") is True  # used by this read: kept over b, which wasn't
    again.put("inline", "d", False)
    assert again.save()
    last = CommitCache.open(tmp_path, {})
    assert [last.get("inline", k) for k in ("a", "b", "c", "d")] == [True, MISSING, True, False]


def test_past_the_byte_cap_the_oldest_half_goes_until_it_fits(tmp_path, monkeypatch):
    monkeypatch.setattr(commit_cache, "MAX_BYTES", 2_000)
    cache = CommitCache.open(tmp_path, {})
    for i in range(200):
        cache.put("hits", f"{i:040x}", ["section:privacy"])
    assert cache.save()
    assert cache.path.stat().st_size <= 2_000
    again = CommitCache.open(tmp_path, {})
    assert again.get("hits", f"{199:040x}") == ["section:privacy"]
    assert again.get("hits", f"{0:040x}") is MISSING


def test_a_textconv_the_vault_sets_never_hides_a_comment(repo):
    from datetime import UTC, datetime

    since, now = datetime(2026, 11, 19, tzinfo=UTC), datetime(2026, 11, 21, tzinfo=UTC)
    want = inline_comments(repo, since=since, now=now)
    (repo / ".gitattributes").write_text("*.md diff=blank\n")
    _git(repo, "config", "diff.blank.textconv", "true")  # shows every Markdown file as empty
    _git(repo, "config", "diff.external", "true")
    cache = CommitCache.open(repo, {})
    assert want
    assert inline_comments(repo, since=since, now=now, cache=cache) == want
    assert True in cache._data["inline"].values()  # the marked commit is kept as marked


def test_a_binary_attribute_the_vault_sets_never_hides_a_comment(repo):
    from datetime import UTC, datetime

    since, now = datetime(2026, 11, 19, tzinfo=UTC), datetime(2026, 11, 21, tzinfo=UTC)
    want = inline_comments(repo, since=since, now=now)
    (repo / ".gitattributes").write_text("*.md -diff\n")  # git would print "Binary files differ"
    cache = CommitCache.open(repo, {})
    assert want
    assert inline_comments(repo, since=since, now=now, cache=cache) == want
    assert True in cache._data["inline"].values()  # the marked commit is kept as marked


def test_a_binary_attribute_the_vault_sets_never_hides_a_closed_wish(repo):
    (repo / "docs" / "wishlist").mkdir(parents=True)
    wish = repo / "docs" / "wishlist" / "2026-11-11-x.md"
    wish.write_text("# x\n\nstatus: open\n")
    _git(repo, "add", "docs")
    _git(repo, "commit", "-q", "-m", "dreaming [2026-11-20]: wishlist — x", date="2026-11-20T15:00:00+00:00")
    wish.write_text("# x\n\nstatus: done\n")
    _git(repo, "commit", "-q", "-am", "dreaming [2026-11-20]: wishlist — x done", date="2026-11-20T16:00:00+00:00")
    done = _git(repo, "rev-parse", "HEAD")
    assert derive(repo, [done])[done].kind == "wishlist-done"
    (repo / ".gitattributes").write_text("*.md -diff\n")
    assert derive(repo, [done])[done].kind == "wishlist-done"
    assert derive(repo, [done], cache=CommitCache.open(repo, {}))[done].kind == "wishlist-done"


def test_a_new_entry_outlives_what_a_full_read_only_looked_up(tmp_path, monkeypatch):
    monkeypatch.setattr(commit_cache, "MAX_ENTRIES", 3)
    cache = CommitCache.open(tmp_path, {})
    for key in ("a", "b", "c"):
        cache.put("inline", key, True)
    assert cache.save()
    again = CommitCache.open(tmp_path, {})
    assert [again.get("inline", k) for k in ("a", "b", "c")] == [True, True, True]
    again.put("inline", "d", False)  # a commit this read worked out: kept, or every read works it out again
    assert again.save()
    assert CommitCache.open(tmp_path, {}).get("inline", "d") is False
