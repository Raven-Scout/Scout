"""Integration-style unit tests for scout.sessions.index against a fake HOME tree."""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import scout.sessions.github as gh
import scout.sessions.index as index_mod
import scout.sessions.transcript as transcript_mod
from scout.sessions import cli_home
from scout.sessions.desktop import PRRef
from scout.sessions.index import INDEX_FILENAME, BuildOptions, build_index, index_path, run, write_index
from scout.sessions.model import Index, dt_to_iso
from scout.sessions.settings import AgentSessionsSettings
from scout.sessions.stats import BuildStats
from scout.sessions.transcript import read_transcript_head
from tests.unit.sessions_helpers import (
    claude_home,
    support_dir,
    write_desktop_config,
    write_desktop_record,
    write_pid_file,
    write_transcript,
)

# Transcript mtimes come from the real clock (write_transcript), so the fixed
# "now" must be the real clock too — otherwise a test run weeks later would see
# every transcript as newer than the desktop records.
NOW = datetime.now(tz=UTC).replace(microsecond=0)
MS = int(NOW.timestamp() * 1000)
UA = "aaaaaaaa-0000-0000-0000-000000000000"
UB = "bbbbbbbb-0000-0000-0000-000000000000"
UC = "cccccccc-0000-0000-0000-000000000000"
UE = "eeeeeeee-0000-0000-0000-000000000000"
UF = "ffffffff-0000-0000-0000-000000000000"
UG = "99999999-0000-0000-0000-000000000000"
UH = "88888888-0000-0000-0000-000000000000"
REPO_DIR = "-Users-alex-code-example-repo"


def _cc_encode(path: str) -> str:
    """Claude Code names a project dir by replacing every non-alphanumeric character of the cwd with "-"."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def _ts(dt: datetime) -> str:
    """A record timestamp the way Claude Code writes it."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _ago(hours: float) -> str:
    return _ts(NOW - timedelta(hours=hours))


def _user(text: str, ts: str) -> dict:
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def _assistant_text(text: str, ts: str) -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
    }


def _gh(argv: list[str]) -> str | None:
    number = argv[2]
    if number == "98":
        return json.dumps(
            {
                "state": "OPEN",
                "isDraft": False,
                "reviewDecision": "CHANGES_REQUESTED",
                "reviewRequests": [],
                "statusCheckRollup": [],
                "mergeStateStatus": "CLEAN",
                "updatedAt": "2026-09-08T11:00:00Z",
            }
        )
    return None


def _world(fake_data_dir: Path, *, gh_ok: bool = True, use_gh: bool = True) -> BuildOptions:
    s, h = support_dir(), claude_home()
    # A: open PR with changes requested, live process, transcript ended on a question.
    write_desktop_record(
        s,
        "local_A",
        cliSessionId=UA,
        lastActivityAt=MS - 3_600_000,
        prs=[
            {
                "prNumber": 98,
                "repo": "example-org/example-repo",
                "url": "https://github.com/example-org/example-repo/pull/98",
            }
        ],
        cwd="/Users/alex/code/example-repo/.claude/worktrees/w1",
        worktreePath="/Users/alex/code/example-repo/.claude/worktrees/w1",
        worktreeName="w1",
        branch="claude/w1",
        sourceBranch="main",
    )
    write_transcript(
        h,
        REPO_DIR + "--claude-worktrees-w1",
        UA,
        [_user("fix it", _ago(2.1)), _assistant_text("Which file?", _ago(2))],
        mtime_ago_hours=2,
    )
    write_pid_file(h, 4242, UA, "/Users/alex/code/example-repo/.claude/worktrees/w1")
    # B: spawned child of A, in the Archived group.
    write_desktop_record(
        s,
        "local_B",
        cliSessionId=UB,
        spawnedFrom={"sessionId": "local_A", "taskId": "task_9"},
        lastActivityAt=MS - 7_200_000,
    )
    # C: transcript unavailable, legacy merged PR.
    write_desktop_record(
        s,
        "local_C",
        cliSessionId=UC,
        transcriptUnavailable=True,
        prNumber=64,
        prRepository="example-org/example-repo",
        prState="MERGED",
        lastActivityAt=MS - 86_400_000,
    )
    # D: fork sharing A's cli id, older — must be deduped away.
    write_desktop_record(s, "local_D", cliSessionId=UA, title="older fork", lastActivityAt=MS - 90_000_000)
    # Groups: A → "Example Repo", B → "Archived".
    write_desktop_config(s, {"cg-1": "Example Repo", "cg-arch": "Archived"}, {"local_A": "cg-1", "local_B": "cg-arch"})
    # E: CLI-only session, recent.
    write_transcript(h, "-Users-alex-code-other", UE, [_user("cli only work", _ago(3))], mtime_ago_hours=3)
    # F: Scout's own scheduled run inside the vault (custom-title first line).
    vault_dir = _cc_encode(str(fake_data_dir))
    write_transcript(
        h,
        vault_dir,
        UF,
        [
            {"type": "custom-title", "customTitle": "scout-morning-briefing-20260908-1150", "sessionId": UF},
            _user("You are Scout…", _ago(0.2)),
        ],
        mtime_ago_hours=0.2,
    )
    # G: CLI-only but 20 days old → outside transcript window, excluded.
    write_transcript(h, "-Users-alex-code-old", UG, [_user("ancient", _ago(20 * 24))], mtime_ago_hours=20 * 24)
    return BuildOptions(
        data_dir=fake_data_dir,
        settings=AgentSessionsSettings(),
        claude_home=h,
        support_dir=s,
        now=NOW,
        use_gh=use_gh,
        gh_runner=_gh,
        gh_available=lambda: gh_ok,
        toplevel=lambda p: None,
        pid_alive=lambda pid: pid == 4242,
    )


def test_build_index_merges_sources_and_derives_state(fake_data_dir: Path) -> None:
    idx = build_index(_world(fake_data_dir))
    by_id = {s.id: s for s in idx.sessions}
    assert set(by_id) == {"local_A", "local_B", "local_C", f"cli:{UE}", f"cli:{UF}"}  # D deduped, G too old

    a = by_id["local_A"]
    assert a.is_open is True and a.state == "needs_you"
    assert a.state_reasons == ["changes requested on PR #98", "ended on a question"]
    assert a.project_key == "/Users/alex/code/example-repo" and a.group_name == "Example Repo"
    assert a.worktree is not None and a.worktree.name == "w1" and a.transcript is not None
    assert a.last_activity_at == dt_to_iso(
        NOW - timedelta(hours=1)
    )  # desktop lastActivityAt beats the older transcript mtime

    b = by_id["local_B"]
    assert b.parent_session_id == "local_A" and b.is_archived is True and b.state == "done"

    c = by_id["local_C"]
    assert c.transcript is None and c.pr is not None and c.pr.state == "MERGED" and c.state == "done"

    e = by_id[f"cli:{UE}"]
    assert e.title is None and e.origin_cwd == "/Users/alex/code/other" and e.transcript is not None
    assert e.transcript.first_prompt == "cli only work" and e.state == "parked"

    f = by_id[f"cli:{UF}"]
    assert f.origin_cwd == str(fake_data_dir)  # matched by encoded name against the vault, not lossily decoded
    assert f.is_scout_run is True and f.title == "scout-morning-briefing-20260908-1150"

    assert idx.source_errors == []
    assert idx.source_counts["desktop"] == 4 and idx.source_counts["cli_only"] == 2
    assert (
        idx.source_counts["open"] == 1 and idx.source_counts["running"] == 0 and idx.source_counts["prs_refreshed"] == 1
    )
    assert idx.display == {"done_visible_hours": 24, "stale_after_days": 3}

    projects = {p.key: p for p in idx.projects}
    repo = projects["/Users/alex/code/example-repo"]
    assert repo.name == "Example Repo" and repo.group_id == "cg-1"
    assert repo.counts["needs_you"] == 1 and repo.counts["done"] == 2
    assert projects["/Users/alex/code/other"].name == "other" and projects["/Users/alex/code/other"].group_id is None

    # Sorted by severity then recency: needs_you first, done last.
    assert idx.sessions[0].id == "local_A" and idx.sessions[-1].state == "done"


def test_vault_dir_with_a_space_and_underscore_still_matches_its_transcripts(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    vault = fake_data_dir.parent / "My_Scout vault"
    (vault / ".scout-cache").mkdir(parents=True)
    write_transcript(
        claude_home(),
        _cc_encode(str(vault)),
        UH,
        [
            {"type": "custom-title", "customTitle": "scout-dreaming-20260908-1830", "sessionId": UH},
            _user("You are Scout…", _ago(0.5)),
        ],
        mtime_ago_hours=0.5,
    )
    opts.data_dir = vault
    idx = build_index(opts)
    h = next(s for s in idx.sessions if s.id == f"cli:{UH}")
    assert h.origin_cwd == str(vault)  # exact match against the vault, not the lossy decode
    assert h.is_scout_run is True


def test_gh_missing_marks_prs_unknown_with_one_error(fake_data_dir: Path) -> None:
    idx = build_index(_world(fake_data_dir, gh_ok=False))
    a = next(s for s in idx.sessions if s.id == "local_A")
    assert a.pr is not None and a.pr.state == "unknown"
    assert a.state == "needs_you" and a.state_reasons == ["ended on a question"]  # question still detected
    assert [e.source for e in idx.source_errors] == ["gh"] and "not found" in idx.source_errors[0].message
    assert idx.source_counts["prs_refreshed"] == 0


def test_index_json_contract_key_sets(fake_data_dir: Path) -> None:
    """The JSON shape scout-app decodes (spec §4.8). Adding or removing a field must fail here."""
    d = json.loads(json.dumps(build_index(_world(fake_data_dir, gh_ok=False)).to_dict()))
    assert set(d) == {
        "schema_version",
        "generated_at",
        "source_counts",
        "source_errors",
        "display",
        "projects",
        "sessions",
    }
    a = next(s for s in d["sessions"] if s["id"] == "local_A")
    assert set(a) == {
        "id",
        "cli_session_id",
        "title",
        "title_source",
        "project_key",
        "group_name",
        "cwd",
        "origin_cwd",
        "worktree",
        "created_at",
        "last_activity_at",
        "model",
        "effort",
        "turns",
        "is_archived",
        "is_open",
        "is_scout_run",
        "parent_session_id",
        "spawned_task_id",
        "scheduled_task_id",
        "prs",
        "pr",
        "transcript",
        "state",
        "state_reasons",
    }
    assert set(a["worktree"]) == {"path", "name", "branch", "source_branch", "dirty"}
    pr_keys = {
        "number",
        "repo",
        "url",
        "state",
        "is_draft",
        "review_decision",
        "review_requested",
        "checks",
        "merge_state",
        "fetched_at",
        "stale",
        "updated_at",
    }
    assert set(a["pr"]) == pr_keys and all(set(p) == pr_keys for p in a["prs"])
    assert set(a["transcript"]) == {"path", "first_prompt", "files_touched", "tool_calls", "last_turn", "mtime_ns"}
    assert set(a["transcript"]["last_turn"]) == {"at", "kind"}
    project = d["projects"][0]
    assert set(project) == {"key", "name", "group_id", "counts"}
    assert set(project["counts"]) == {"needs_you", "running", "waiting", "parked", "stale", "done"}
    assert d["source_errors"] and all(set(e) == {"source", "message"} for e in d["source_errors"])
    assert set(d["display"]) == {"done_visible_hours", "stale_after_days"}
    assert set(d["source_counts"]) == {"desktop", "cli_only", "open", "running", "prs_refreshed"}


def test_use_gh_false_is_silent(fake_data_dir: Path) -> None:
    idx = build_index(_world(fake_data_dir, use_gh=False))
    assert idx.source_errors == []


def test_malformed_desktop_record_is_a_source_error_not_a_crash(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    (support_dir() / "claude-code-sessions" / "org-0000" / "user-0000" / "local_bad.json").write_text(
        "{", encoding="utf-8"
    )
    idx = build_index(opts)
    assert any(e.source == "desktop" and "local_bad.json" in e.message for e in idx.source_errors)
    assert len(idx.sessions) == 5


# ----- spec §4.12: no single malformed input aborts the build ---------------------------


def _ids(idx: Index) -> set[str]:
    return {s.id for s in idx.sessions}


ALL_IDS = {"local_A", "local_B", "local_C", f"cli:{UE}", f"cli:{UF}"}


def test_bad_pid_files_never_abort_the_build(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    h = claude_home()
    write_pid_file(h, 0, UE, "/Users/alex/code/other")  # process-group pid: malformed, not "alive"
    write_pid_file(h, 2**40, UB, "/Users/alex/code/example-repo")  # os.kill raises OverflowError
    opts.pid_alive = lambda pid: pid == 4242 or cli_home.pid_alive(pid)
    idx = build_index(opts)
    assert _ids(idx) == ALL_IDS
    assert [(e.source, e.message) for e in idx.source_errors] == [
        ("claude-home", "0.json: pid or sessionId missing or malformed")
    ]
    by_id = {s.id: s for s in idx.sessions}
    assert by_id["local_A"].is_open is True
    assert by_id[f"cli:{UE}"].is_open is False and by_id["local_B"].is_open is False


def test_non_string_text_part_in_a_transcript_never_aborts_the_build(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    write_transcript(
        claude_home(),
        "-Users-alex-code-other",
        UE,
        [
            {"type": "user", "message": {"content": [{"type": "text", "text": {"nested": "x"}}]}},
            _user("cli only work", _ago(3)),
        ],
        mtime_ago_hours=3,
    )
    idx = build_index(opts)
    assert _ids(idx) == ALL_IDS and idx.source_errors == []
    e = next(s for s in idx.sessions if s.id == f"cli:{UE}")
    assert e.transcript is not None and e.transcript.first_prompt == "cli only work"


def test_wrongly_typed_transcript_cache_entry_is_ignored(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    a_path = claude_home() / "projects" / (REPO_DIR + "--claude-worktrees-w1") / f"{UA}.jsonl"
    st = a_path.stat()
    info = {
        "path": str(a_path),
        "first_prompt": "stale",
        "files_touched": [],
        "tool_calls": 0,
        "last_turn": "x",  # used to raise AttributeError out of load_transcript_cache
        "mtime_ns": st.st_mtime_ns,
    }
    checkpoint = {  # matches the file exactly: only the bad info keeps the entry from being served
        "dev": st.st_dev,
        "ino": st.st_ino,
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "offset": st.st_size,
        "head_sha1": "0" * 40,
        "lines": 2,
        "first_prompt_final": True,
        "files_smallest": [],
        "tool_calls": 0,
        "last_assistant": "end_turn",
        "pending_questions": [],
        "last_ts": None,
        "head_lines": 2,
        "cwd_match": None,
        "cwd_first": None,
        "custom_title": None,
    }
    entry = {"info": info, "checkpoint": checkpoint, "head": {"recorded_cwd": None, "custom_title": None}}
    (fake_data_dir / ".scout-cache" / "sessions-transcripts.cache.json").write_text(
        json.dumps({"version": transcript_mod._CACHE_VERSION, "entries": {str(a_path): entry}}),
        encoding="utf-8",
    )
    idx = build_index(opts)
    assert _ids(idx) == ALL_IDS and idx.source_errors == []
    a = next(s for s in idx.sessions if s.id == "local_A")
    assert a.transcript is not None and a.transcript.first_prompt == "fix it"  # re-parsed, not the bad entry


def test_a_plan_1_transcript_cache_is_rebuilt_as_the_current_version(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    a_path = claude_home() / "projects" / (REPO_DIR + "--claude-worktrees-w1") / f"{UA}.jsonl"
    plan_1 = {
        str(a_path): {
            "path": str(a_path),
            "first_prompt": "stale",
            "files_touched": [],
            "tool_calls": 0,
            "last_turn": {"at": None, "kind": "end_turn"},
            "mtime_ns": a_path.stat().st_mtime_ns,  # an mtime match was all plan 1 needed to serve it
        }
    }
    cache_file = fake_data_dir / ".scout-cache" / "sessions-transcripts.cache.json"
    cache_file.write_text(json.dumps(plan_1), encoding="utf-8")
    stats = BuildStats()
    idx = build_index(opts, stats=stats)
    a = next(s for s in idx.sessions if s.id == "local_A")
    assert a.transcript is not None and a.transcript.first_prompt == "fix it"
    assert stats.transcripts_full_parsed == 3  # A, E and F: the upgrade build is a cold one
    assert json.loads(cache_file.read_text(encoding="utf-8"))["version"] == transcript_mod._CACHE_VERSION == 3


def test_wrongly_typed_pr_cache_entry_is_ignored(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    key = "example-org/example-repo#98"
    entry = {
        "number": 98,
        "repo": "example-org/example-repo",
        "url": None,
        "state": [],  # unhashable: used to raise TypeError in refresh_pr_states
        "is_draft": False,
        "review_decision": "",
        "review_requested": False,
        "checks": "none",
        "merge_state": "CLEAN",
        "fetched_at": dt_to_iso(NOW),
        "stale": False,
        "updated_at": None,
    }
    (fake_data_dir / ".scout-cache" / "sessions-pr.cache.json").write_text(json.dumps({key: entry}), encoding="utf-8")
    idx = build_index(opts)
    assert _ids(idx) == ALL_IDS and idx.source_errors == []
    a = next(s for s in idx.sessions if s.id == "local_A")
    assert a.pr is not None and a.pr.state == "OPEN" and a.pr.review_decision == "CHANGES_REQUESTED"  # refetched


def test_a_transcript_that_fails_to_parse_is_a_source_error(
    fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = index_mod.transcript_info

    def flaky(path: Path, **kw: object) -> object:
        if path.stem == UE:
            raise ValueError("unexpected row shape")
        return real(path, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(index_mod, "transcript_info", flaky)
    idx = build_index(_world(fake_data_dir))
    assert _ids(idx) == ALL_IDS
    assert [(e.source, e.message) for e in idx.source_errors] == [("transcript", f"{UE}.jsonl: unexpected row shape")]
    by_id = {s.id: s for s in idx.sessions}
    assert by_id[f"cli:{UE}"].transcript is None and by_id["local_A"].transcript is not None


def test_a_cli_only_transcript_that_fails_is_a_source_error(
    fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_lookup, real_read = index_mod.transcript_head, index_mod.read_transcript_head

    def lookup(path: Path, **kw: object) -> object:
        if path.stem == UE:
            raise OSError("vanished")  # the cache could not serve it, so the head is read alone
        return real_lookup(path, **kw)  # type: ignore[arg-type]

    def flaky(path: Path) -> object:
        if path.stem == UE:
            raise RuntimeError("head unreadable")
        return real_read(path)

    monkeypatch.setattr(index_mod, "transcript_head", lookup)
    monkeypatch.setattr(index_mod, "read_transcript_head", flaky)
    idx = build_index(_world(fake_data_dir))
    assert _ids(idx) == ALL_IDS - {f"cli:{UE}"}
    assert [(e.source, e.message) for e in idx.source_errors] == [("transcript", f"{UE}.jsonl: head unreadable")]
    assert idx.source_counts["cli_only"] == 1


def test_index_build_survives_collector_failure(
    fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import scout.kb.usage.collect as usage_collect

    baseline = build_index(_world(fake_data_dir))

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("usage broke")

    monkeypatch.setattr(usage_collect, "update_from_index", boom)
    stats = BuildStats()
    idx = build_index(_world(fake_data_dir), stats=stats)
    assert stats.kb_usage_errors == 1
    assert idx.source_errors == baseline.source_errors
    assert _ids(idx) == _ids(baseline)
    err = capsys.readouterr().err
    # The type and where the engine was, never the text: it can name a path.
    assert re.search(r"kb usage: RuntimeError at sessions/index\.py:\d+ in build_index\n", err)
    assert "usage broke" not in err


def test_index_build_fills_the_ledger_only_inside_its_data_dir(fake_data_dir: Path) -> None:
    stats = BuildStats()
    build_index(_world(fake_data_dir), stats=stats)
    assert stats.kb_usage_errors == 0
    assert (fake_data_dir / ".scout-cache" / "kb-usage.state.json").exists()


def test_run_writes_index_and_caches_atomically(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    idx, path = run(opts=opts)
    assert path == index_path(fake_data_dir) == fake_data_dir / ".scout-cache" / INDEX_FILENAME
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert list(on_disk)[0] == "schema_version" and on_disk["schema_version"] == 1
    assert len(on_disk["sessions"]) == len(idx.sessions)
    assert not list((fake_data_dir / ".scout-cache").glob("*.tmp"))
    assert (fake_data_dir / ".scout-cache" / "sessions-transcripts.cache.json").exists()
    assert (fake_data_dir / ".scout-cache" / "sessions-pr.cache.json").exists()


def test_a_rebuild_decodes_no_unchanged_desktop_record(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    cold = BuildStats()
    first = build_index(opts, stats=cold)
    assert cold.desktop_decoded == 4 and "desktop" in cold.caches_written
    assert (fake_data_dir / ".scout-cache" / "sessions-desktop.cache.json").exists()

    warm = BuildStats()
    second = build_index(opts, stats=warm)
    assert warm.desktop_decoded == 0 and "desktop" not in warm.caches_written
    assert second.to_dict()["sessions"] == first.to_dict()["sessions"]
    assert second.to_dict()["projects"] == first.to_dict()["projects"]


def test_run_removes_legacy_transcript_cache(fake_data_dir: Path) -> None:
    legacy = fake_data_dir / ".scout-cache" / "cc-sessions.cache.json"
    legacy.write_text("{}", encoding="utf-8")
    run(opts=_world(fake_data_dir))
    assert not legacy.exists()


def test_second_run_reuses_pr_cache_within_ttl(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    run(opts=opts)
    calls: list[list[str]] = []

    def counting(argv: list[str]) -> str | None:
        calls.append(argv)
        return _gh(argv)

    opts.gh_runner = counting
    opts.now = NOW + timedelta(minutes=5)
    idx, _ = run(opts=opts)
    assert calls == [] and idx.source_counts["prs_refreshed"] == 0


def test_write_index_raises_when_directory_is_a_file(tmp_path: Path) -> None:
    blocker = tmp_path / "cache"
    blocker.write_text("not a dir", encoding="utf-8")
    idx = Index(generated_at="x", source_counts={}, source_errors=[], display={}, projects=[], sessions=[])
    with pytest.raises(OSError):
        write_index(idx, blocker / INDEX_FILENAME)


def test_run_with_render_writes_digest(fake_data_dir: Path) -> None:
    run(opts=_world(fake_data_dir), render=True, tz_name="UTC")
    digest = (fake_data_dir / ".scout-cache" / "cc-sessions.md").read_text(encoding="utf-8")
    assert digest.startswith("# Claude Code Sessions — state digest")
    assert "## Needs you (1)" in digest
    # Session A: record title "Fix the parser", group "Example Repo", both matched signals, PR url, 1h idle.
    assert (
        "- **Fix the parser** — Example Repo — changes requested on PR #98; ended on a question"
        " — https://github.com/example-org/example-repo/pull/98 — last active 1h ago"
    ) in digest
    assert "scout-morning-briefing" not in digest  # Scout's own run excluded from the digest


@pytest.mark.parametrize(("cap", "expected"), [(1, ["2"]), (2, ["2", "1"]), (3, ["2", "1"])])
def test_cold_cache_fetches_recent_live_sessions_prs_first(fake_data_dir: Path, cap: int, expected: list[str]) -> None:
    s = support_dir()
    repo = "example-org/example-repo"
    # The desktop store lists local_A first, but A is the older of the two live sessions.
    write_desktop_record(s, "local_A", lastActivityAt=MS - 5 * 3_600_000, prs=[{"prNumber": 1, "repo": repo}])
    write_desktop_record(s, "local_B", lastActivityAt=MS - 3_600_000, prs=[{"prNumber": 2, "repo": repo}])
    # C is the most recently active but archived: its PR is never fetched, even with budget left.
    write_desktop_record(s, "local_C", isArchived=True, lastActivityAt=MS - 60_000, prs=[{"prNumber": 3, "repo": repo}])
    calls: list[str] = []

    def runner(argv: list[str]) -> str | None:
        calls.append(argv[2])
        return json.dumps({"state": "OPEN", "mergeStateStatus": "BLOCKED"})

    opts = BuildOptions(
        data_dir=fake_data_dir,
        settings=AgentSessionsSettings(pr_fetch_cap=cap),
        claude_home=claude_home(),
        support_dir=s,
        now=NOW,
        gh_runner=runner,
        gh_available=lambda: True,
        toplevel=lambda p: None,
        pid_alive=lambda pid: False,
    )
    build_index(opts)
    assert calls == expected


def test_digest_is_written_atomically(fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    replaced: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def spy(src: str, dst: str) -> None:
        replaced.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    run(opts=_world(fake_data_dir), render=True, tz_name="UTC")
    digest = fake_data_dir / ".scout-cache" / "cc-sessions.md"
    temps = [src for src, dst in replaced if dst == digest]
    assert len(temps) == 1 and temps[0].parent == digest.parent and temps[0].name.startswith(".cc-sessions.md.")
    assert stat.S_IMODE(digest.stat().st_mode) == 0o600
    assert not list(digest.parent.glob("*.tmp"))


def test_digest_write_failure_propagates_and_main_returns_1(
    fake_data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    digest = fake_data_dir / ".scout-cache" / "cc-sessions.md"
    digest.mkdir()  # a directory where the digest goes: the replace fails
    with pytest.raises(OSError):
        run(opts=_world(fake_data_dir), render=True, tz_name="UTC")
    assert not list(digest.parent.glob("*.tmp"))
    assert index_mod.main(render=True, use_gh=False, tz_name="UTC") == 1
    assert "could not write" in capsys.readouterr().err


def test_a_deleted_transcript_drops_out_of_the_transcript_cache(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    run(opts=opts)
    cache_file = fake_data_dir / ".scout-cache" / "sessions-transcripts.cache.json"
    e_path = claude_home() / "projects" / "-Users-alex-code-other" / f"{UE}.jsonl"
    a_path = claude_home() / "projects" / (REPO_DIR + "--claude-worktrees-w1") / f"{UA}.jsonl"
    assert {str(e_path), str(a_path)} <= set(json.loads(cache_file.read_text(encoding="utf-8"))["entries"])
    e_path.unlink()
    run(opts=opts)
    cached = set(json.loads(cache_file.read_text(encoding="utf-8"))["entries"])
    assert str(e_path) not in cached and str(a_path) in cached


def test_a_pr_no_longer_referenced_drops_out_of_the_pr_cache(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    run(opts=opts)
    pr_file = fake_data_dir / ".scout-cache" / "sessions-pr.cache.json"
    assert set(json.loads(pr_file.read_text(encoding="utf-8"))) == {
        "example-org/example-repo#98",
        "example-org/example-repo#64",
    }
    write_desktop_record(support_dir(), "local_A", cliSessionId=UA, lastActivityAt=MS - 3_600_000)  # PR link gone
    run(opts=opts)
    assert set(json.loads(pr_file.read_text(encoding="utf-8"))) == {"example-org/example-repo#64"}


def test_build_options_defaults_honour_monkeypatched_gh(fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(gh, "gh_available", lambda: False)
    monkeypatch.setattr(gh, "default_runner", lambda argv: calls.append(argv))
    from scout.sessions.index import default_options

    opts = default_options(fake_data_dir)
    assert opts.gh_available() is False
    opts.gh_runner(["pr", "view", "1"])
    assert calls == [["pr", "view", "1"]]


def test_build_options_toplevel_honors_monkeypatch(fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import scout.sessions.derive as derive_mod
    from scout.sessions.index import default_options

    monkeypatch.setattr(derive_mod, "repo_root", lambda p: "/patched")
    assert default_options(fake_data_dir).toplevel("/anything") == "/patched"


def test_project_roots_are_resolved_once_per_distinct_path(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    asked: list[str] = []

    def counting(path: str) -> str | None:
        asked.append(path)
        return None

    opts.toplevel = counting
    idx = build_index(opts)
    assert sorted(asked) == sorted({s.origin_cwd for s in idx.sessions if s.origin_cwd})


def test_an_unchanged_rebuild_rewrites_no_cache(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    first = BuildStats()
    run(opts=opts, stats=first)
    assert sorted(first.caches_written) == ["desktop", "prs", "transcripts"]
    cache_dir = fake_data_dir / ".scout-cache"
    before = {p.name: p.stat().st_mtime_ns for p in cache_dir.glob("sessions-*.cache.json")}
    assert len(before) == 3

    again = BuildStats()
    run(opts=opts, stats=again)
    assert again.caches_written == []
    assert {p.name: p.stat().st_mtime_ns for p in cache_dir.glob("sessions-*.cache.json")} == before


def test_a_grown_transcript_rewrites_only_the_transcript_cache(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    run(opts=opts)
    a_path = claude_home() / "projects" / (REPO_DIR + "--claude-worktrees-w1") / f"{UA}.jsonl"
    row = _assistant_text("Found it: the parser skips blank lines.", "2026-09-08T10:00:09.000Z")
    with a_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, separators=(",", ":")) + "\n")
    st = a_path.stat()
    os.utime(a_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    stats = BuildStats()
    idx, _ = run(opts=opts, stats=stats)
    assert stats.caches_written == ["transcripts"] and stats.transcripts_tail_parsed == 1
    a = next(s for s in idx.sessions if s.id == "local_A")
    assert a.transcript is not None and a.transcript.last_turn.kind == "end_turn"


def _gh_options(fake_data_dir: Path, runner: gh.Runner, *, cap: int = 25) -> BuildOptions:
    return BuildOptions(
        data_dir=fake_data_dir,
        settings=AgentSessionsSettings(pr_fetch_cap=cap),
        claude_home=claude_home(),
        support_dir=support_dir(),
        now=NOW,
        gh_runner=runner,
        gh_available=lambda: True,
        toplevel=lambda p: None,
        pid_alive=lambda pid: False,
    )


def _seed_pr_cache(fake_data_dir: Path, number: int, payload: dict, *, fetched_ago: timedelta) -> None:
    ref = PRRef(number=number, repo="example-org/example-repo", url=None, legacy_state=None)
    info = gh.pr_info_from_payload(ref, payload, fetched_at=dt_to_iso(NOW - fetched_ago))
    gh.write_pr_cache(fake_data_dir / ".scout-cache" / gh.PR_CACHE_FILENAME, {ref.key: info})


def test_archived_sessions_prs_never_take_the_fetch_budget_from_a_live_one(fake_data_dir: Path) -> None:
    s = support_dir()
    repo = "example-org/example-repo"
    # B is live and its PR was fetched 20 minutes ago, past the 10-minute TTL. Thirty archived
    # sessions link PRs that were never fetched; those used to sort first and take the whole cap.
    write_desktop_record(s, "local_B", lastActivityAt=MS - 3_600_000, prs=[{"prNumber": 2, "repo": repo}])
    for n in range(30):
        write_desktop_record(
            s, f"local_C{n:02d}", isArchived=True, lastActivityAt=MS - 60_000, prs=[{"prNumber": 100 + n, "repo": repo}]
        )
    _seed_pr_cache(
        fake_data_dir, 2, {"state": "OPEN", "mergeStateStatus": "BLOCKED"}, fetched_ago=timedelta(minutes=20)
    )
    calls: list[str] = []

    def runner(argv: list[str]) -> str | None:
        calls.append(argv[2])
        return json.dumps({"state": "OPEN", "reviewDecision": "CHANGES_REQUESTED", "mergeStateStatus": "CLEAN"})

    idx = build_index(_gh_options(fake_data_dir, runner, cap=1))
    assert calls == ["2"]
    b = next(x for x in idx.sessions if x.id == "local_B")
    assert b.state == "needs_you" and b.pr is not None and b.pr.review_decision == "CHANGES_REQUESTED"
    archived = [x for x in idx.sessions if x.is_archived]
    assert len(archived) == 30
    assert all(x.pr is not None and x.pr.state == "unknown" and not x.pr.stale for x in archived)


def test_an_archived_sessions_cached_pr_state_is_served_and_kept_without_a_fetch(fake_data_dir: Path) -> None:
    repo = "example-org/example-repo"
    write_desktop_record(support_dir(), "local_C", isArchived=True, prs=[{"prNumber": 3, "repo": repo}])
    _seed_pr_cache(
        fake_data_dir,
        3,
        {"state": "OPEN", "reviewDecision": "APPROVED", "mergeStateStatus": "CLEAN"},
        fetched_ago=timedelta(days=2),
    )
    calls: list[str] = []
    idx, _ = run(opts=_gh_options(fake_data_dir, lambda argv: calls.append(argv[2])))
    c = next(x for x in idx.sessions if x.id == "local_C")
    assert calls == []
    assert c.state == "done" and c.pr is not None and c.pr.review_decision == "APPROVED"
    pr_file = fake_data_dir / ".scout-cache" / gh.PR_CACHE_FILENAME
    assert set(json.loads(pr_file.read_text(encoding="utf-8"))) == {f"{repo}#3"}


def test_a_pr_linked_to_a_live_and_an_archived_session_is_fetched(fake_data_dir: Path) -> None:
    s = support_dir()
    repo = "example-org/example-repo"
    write_desktop_record(s, "local_A", isArchived=True, lastActivityAt=MS - 60_000, prs=[{"prNumber": 4, "repo": repo}])
    write_desktop_record(s, "local_B", lastActivityAt=MS - 3_600_000, prs=[{"prNumber": 4, "repo": repo}])
    calls: list[str] = []

    def runner(argv: list[str]) -> str | None:
        calls.append(argv[2])
        return json.dumps({"state": "OPEN", "mergeStateStatus": "BLOCKED"})

    idx = build_index(_gh_options(fake_data_dir, runner))
    assert calls == ["4"]
    assert all(x.pr is not None and x.pr.state == "OPEN" for x in idx.sessions)


# ----- custom titles, records without a CLI id, list_main -------------------------------


def test_custom_title_skips_garbled_and_untitled_rows_in_the_head(tmp_path: Path) -> None:
    path = tmp_path / f"{UA}.jsonl"
    path.write_text(
        "\n".join(
            [
                '{"type": "custom-title", "customTitle": ',  # cut mid-write
                json.dumps({"type": "custom-title", "customTitle": ""}),
                json.dumps({"type": "custom-title", "customTitle": 42}),
                json.dumps({"type": "custom-title", "customTitle": "scout-research-20260908-0300"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert read_transcript_head(path).custom_title == "scout-research-20260908-0300"


def test_custom_title_only_reads_the_head(tmp_path: Path) -> None:
    path = tmp_path / f"{UA}.jsonl"
    rows = [_user(f"turn {i}", "2026-09-08T10:00:00.000Z") for i in range(transcript_mod._CUSTOM_TITLE_HEAD_LINES)]
    rows.append({"type": "custom-title", "customTitle": "too late"})
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert read_transcript_head(path).custom_title is None


def test_custom_title_of_an_unreadable_transcript_is_none(tmp_path: Path) -> None:
    unreadable = tmp_path / f"{UA}.jsonl"
    unreadable.mkdir()  # opening a directory raises an OSError
    assert read_transcript_head(unreadable).custom_title is None


def test_a_desktop_session_without_a_cli_id_is_still_indexed(fake_data_dir: Path) -> None:
    s = support_dir()
    write_desktop_record(s, "local_N", cliSessionId=None, title="Draft the notes", lastActivityAt=MS - 60_000)
    # A record with no usable cwd contributes nothing to the CLI-dir lookup.
    write_desktop_record(s, "local_M", cliSessionId=UH, cwd="", originCwd=None, lastActivityAt=MS - 120_000)
    idx = build_index(_gh_options(fake_data_dir, lambda argv: None))
    by_id = {x.id: x for x in idx.sessions}
    assert set(by_id) == {"local_N", "local_M"} and idx.source_errors == []
    n = by_id["local_N"]
    assert n.cli_session_id is None and n.title == "Draft the notes"
    assert n.transcript is None and n.is_open is False


def test_a_transcript_marked_unavailable_is_never_parsed(fake_data_dir: Path) -> None:
    s, h = support_dir(), claude_home()
    write_desktop_record(s, "local_Q", cliSessionId=UH, transcriptUnavailable=True, lastActivityAt=MS - 86_400_000)
    write_transcript(h, REPO_DIR, UH, [_user("hello", "2026-09-08T10:00:00.000Z")], mtime_ago_hours=1)
    idx = build_index(_gh_options(fake_data_dir, lambda argv: None))
    q = next(x for x in idx.sessions if x.id == "local_Q")
    assert q.transcript is None
    # The file's mtime still counts as activity: newer than the record's lastActivityAt.
    last = datetime.fromisoformat(q.last_activity_at.replace("Z", "+00:00")) if q.last_activity_at else None
    assert last is not None and NOW - last < timedelta(hours=2)


def test_run_survives_a_legacy_cache_it_cannot_delete(fake_data_dir: Path) -> None:
    legacy = fake_data_dir / ".scout-cache" / index_mod.LEGACY_CACHE_FILENAME
    legacy.mkdir()  # exists, but unlink() raises
    _, path = run(opts=_world(fake_data_dir))
    assert path.exists() and legacy.is_dir()


def _list(capsys: pytest.CaptureFixture[str], **over: object) -> tuple[int, str, str]:
    kw: dict[str, object] = {
        "states": [],
        "project": None,
        "include_archived": False,
        "include_scout_runs": False,
        "json_out": True,
    }
    kw.update(over)
    rc = index_mod.list_main(**kw)  # type: ignore[arg-type]
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_list_main_hides_scout_runs_unless_asked(fake_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(opts=_world(fake_data_dir))
    rc, out, _ = _list(capsys)
    assert rc == 0 and f"cli:{UF}" not in {r["id"] for r in json.loads(out)}
    rc, out, _ = _list(capsys, include_scout_runs=True)
    assert rc == 0 and f"cli:{UF}" in {r["id"] for r in json.loads(out)}


def test_list_main_says_when_nothing_matches(fake_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(opts=_world(fake_data_dir))
    rc, out, _ = _list(capsys, project="no-such-project", json_out=False)
    assert rc == 0 and out == "no sessions match\n"


def test_list_main_reports_an_unreadable_index(fake_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    index_path(fake_data_dir).write_text("{half an index", encoding="utf-8")
    rc, out, err = _list(capsys)
    assert rc == 1 and out == "" and err.startswith("session list: could not read the index: ")


# ----- last activity is the last record, not the file mtime (#211) --------------------

UX = "77777777-0000-0000-0000-000000000000"
UY = "66666666-0000-0000-0000-000000000000"


def _session(idx: Index, sid: str):  # noqa: ANN202
    return next(s for s in idx.sessions if s.id == sid)


def test_a_touched_transcript_keeps_its_last_record_time(fake_data_dir: Path) -> None:
    """Something other than the user rewrote the file today; its last record is three days old."""
    opts = _world(fake_data_dir)
    last = NOW - timedelta(days=3)
    write_transcript(
        claude_home(),
        "-Users-alex-code-sandbox",
        UX,
        [_user("try the prototype", _ts(last - timedelta(minutes=5))), _assistant_text("Done.", _ts(last))],
        mtime_ago_hours=0.5,
    )
    s = _session(build_index(opts), f"cli:{UX}")
    assert s.last_activity_at == dt_to_iso(last)

    run(opts=opts, render=True, tz_name="UTC")
    digest = (fake_data_dir / ".scout-cache" / "cc-sessions.md").read_text(encoding="utf-8")
    assert "try the prototype" not in digest.split("## Activity", 1)[1]  # outside the 24h window


def test_a_desktop_session_takes_its_last_record_over_the_mtime(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    write_desktop_record(support_dir(), "local_X", cliSessionId=UY, lastActivityAt=MS - 5 * 3_600_000)
    last = NOW - timedelta(hours=4)
    write_transcript(
        claude_home(), "-Users-alex-code-sandbox", UY, [_user("check the build", _ts(last))], mtime_ago_hours=0.1
    )
    assert _session(build_index(opts), "local_X").last_activity_at == dt_to_iso(last)


def test_a_desktop_session_outside_the_window_keeps_its_own_time(fake_data_dir: Path) -> None:
    """Its transcript is never read, so a touched file must not move the record's time."""
    opts = _world(fake_data_dir)
    write_desktop_record(support_dir(), "local_X", cliSessionId=UY, lastActivityAt=MS - 60 * 86_400_000)
    write_transcript(
        claude_home(), "-Users-alex-code-sandbox", UY, [_user("old", _ago(60 * 24))], mtime_ago_hours=20 * 24
    )
    assert _session(build_index(opts), "local_X").last_activity_at == dt_to_iso(NOW - timedelta(days=60))


def test_a_cli_only_session_whose_last_record_left_the_window_is_dropped(fake_data_dir: Path) -> None:
    """Step 2 admits on the mtime; the last record decides (#211)."""
    opts = _world(fake_data_dir)
    write_transcript(
        claude_home(), "-Users-alex-code-sandbox", UX, [_user("long ago", _ago(20 * 24))], mtime_ago_hours=1
    )
    idx = build_index(opts)
    assert f"cli:{UX}" not in {s.id for s in idx.sessions}
    assert idx.source_counts["cli_only"] == 2  # E and F from the world, as before


def test_a_transcript_without_record_times_falls_back_to_its_mtime(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    path = write_transcript(
        claude_home(),
        "-Users-alex-code-sandbox",
        UX,
        [{"type": "user", "message": {"role": "user", "content": "no timestamp"}}],
        mtime_ago_hours=1,
    )
    s = _session(build_index(opts), f"cli:{UX}")
    assert s.last_activity_at == index_mod.ns_to_iso(path.stat().st_mtime_ns)


# ----- a CLI-only session's directory comes from its records (#212) -------------------


def _cwd_user(text: str, cwd: str) -> dict:
    return {**_user(text, _ts(NOW - timedelta(hours=1))), "cwd": cwd}


def test_a_cli_only_session_reads_its_directory_from_the_records(fake_data_dir: Path) -> None:
    """`-Users-alex-code-data-tools` decodes to a path that does not exist; the record says which."""
    opts = _world(fake_data_dir)
    write_transcript(
        claude_home(),
        "-Users-alex-code-data-tools",
        UX,
        [_cwd_user("tidy the loader", "/Users/alex/code/data_tools")],
    )
    s = _session(build_index(opts), f"cli:{UX}")
    assert s.origin_cwd == s.cwd == s.project_key == "/Users/alex/code/data_tools"


def test_a_cli_only_session_without_cwd_records_is_kept_with_the_decoded_path(fake_data_dir: Path) -> None:
    """No row names a cwd: the session stays in the index, under the lossy decode as before."""
    opts = _world(fake_data_dir)
    write_transcript(claude_home(), "-Users-alex-code-sandbox", UX, [_user("no cwd here", _ago(1))])
    s = _session(build_index(opts), f"cli:{UX}")
    assert s.origin_cwd == s.project_key == "/Users/alex/code/sandbox"
    assert s.transcript is not None and s.transcript.first_prompt == "no cwd here"


def test_the_record_matching_the_directory_name_wins(fake_data_dir: Path) -> None:
    """A session that moved into a worktree records both; the project is the one its dir encodes."""
    opts = _world(fake_data_dir)
    write_transcript(
        claude_home(),
        "-Users-alex-code-example-suite",
        UX,
        [
            {"type": "file-history-snapshot", "cwd": "/Users/alex/code/example-suite/.claude/worktrees/w2"},
            _cwd_user("start", "/Users/alex/code/example-suite"),
        ],
    )
    assert _session(build_index(opts), f"cli:{UX}").origin_cwd == "/Users/alex/code/example-suite"


def test_a_session_whose_records_never_match_its_directory_uses_the_first_one(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    write_transcript(claude_home(), "-Users-alex-code-old-name", UX, [_cwd_user("resume", "/Users/alex/code/new_name")])
    assert _session(build_index(opts), f"cli:{UX}").origin_cwd == "/Users/alex/code/new_name"


# ----- ... and is kept in the transcript cache (#368) -----------------------------------


def _suite_session() -> Path:
    """A CLI-only session launched in example-suite that moved into a worktree."""
    return write_transcript(
        claude_home(),
        "-Users-alex-code-example-suite",
        UX,
        [
            {"type": "custom-title", "customTitle": "suite tidy"},
            {"type": "file-history-snapshot", "cwd": "/Users/alex/code/example-suite/.claude/worktrees/w2"},
            _cwd_user("start", "/Users/alex/code/example-suite"),
        ],
    )


def test_an_unchanged_rebuild_opens_no_cli_only_transcript(
    fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opts = _world(fake_data_dir)
    _suite_session()
    cold = BuildStats()
    first = build_index(opts, stats=cold)
    assert cold.cli_only_heads_read == 0  # the head comes from the parse, not a read of its own
    s = _session(first, f"cli:{UX}")
    assert (s.origin_cwd, s.title) == ("/Users/alex/code/example-suite", "suite tidy")

    real_open = Path.open

    def no_transcripts(self: Path, *a: object, **k: object) -> object:
        if self.suffix == ".jsonl":
            raise AssertionError(f"an unchanged transcript was opened: {self.name}")
        return real_open(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "open", no_transcripts)
    warm = BuildStats()
    again = build_index(opts, stats=warm)
    assert again.source_errors == []
    assert again.to_dict()["sessions"] == first.to_dict()["sessions"]  # PR counts differ: served from cache
    assert (warm.transcripts_full_parsed, warm.transcripts_tail_parsed, warm.cli_only_heads_read) == (0, 0, 0)


def test_a_cli_only_session_whose_head_is_rewritten_resolves_its_directory_again(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    path = _suite_session()
    run(opts=opts)
    st = path.stat()
    with path.open("r+b") as f:  # the same file, grown, its first bytes changed
        f.write(json.dumps(_cwd_user("start over", "/Users/alex/code/example_suite"), separators=(",", ":")).encode())
        f.write(b"\n" * (st.st_size + 1))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    stats = BuildStats()
    idx, _ = run(opts=opts, stats=stats)
    s = _session(idx, f"cli:{UX}")
    assert s.origin_cwd == "/Users/alex/code/example_suite" and s.title is None
    assert stats.transcripts_full_parsed == 1 and stats.cli_only_heads_read == 0


def test_a_cli_only_session_finds_its_launch_directory_in_an_appended_row(fake_data_dir: Path) -> None:
    opts = _world(fake_data_dir)
    path = write_transcript(
        claude_home(),
        "-Users-alex-code-example-suite",
        UX,
        [{"type": "file-history-snapshot", "cwd": "/Users/alex/code/example-suite/.claude/worktrees/w2"}],
    )
    first, _ = run(opts=opts)
    assert _session(first, f"cli:{UX}").origin_cwd == "/Users/alex/code/example-suite/.claude/worktrees/w2"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(_cwd_user("start", "/Users/alex/code/example-suite"), separators=(",", ":")) + "\n")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    stats = BuildStats()
    idx, _ = run(opts=opts, stats=stats)
    assert _session(idx, f"cli:{UX}").origin_cwd == "/Users/alex/code/example-suite"
    assert stats.transcripts_tail_parsed == 1 and stats.cli_only_heads_read == 0


def test_a_failed_head_lookup_reads_the_head_alone(fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opts = _world(fake_data_dir)
    _suite_session()
    baseline = build_index(opts)

    def broken(path: Path, **_k: object) -> object:
        raise ValueError("unexpected checkpoint")

    monkeypatch.setattr(index_mod, "transcript_head", broken)
    stats = BuildStats()
    idx = build_index(opts, stats=stats)
    assert idx.source_errors == [] and idx.to_dict()["sessions"] == baseline.to_dict()["sessions"]
    assert stats.cli_only_heads_read == 3  # E, F and the suite session
