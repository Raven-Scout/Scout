"""Filling the KB usage ledger from sessions, and the backfill (kb usage, part 6)."""

from __future__ import annotations

import builtins
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scout.kb.usage import collect as collect_mod
from scout.kb.usage.collect import (
    CollectResult,
    SessionSource,
    backfill,
    collect,
    subagent_paths,
    update_from_index,
)
from scout.kb.usage.extract import FileMark, reason_line
from scout.kb.usage.ledger import LEDGER_NAME, UsageState, load_state, read_ledger, save_state
from scout.sessions.stats import BuildStats

TS = "2026-11-20T10:00:00.000Z"
TS2 = "2026-11-20T10:05:00.000Z"
ATLAS = "knowledge-base/projects/atlas/atlas.md"
NOTE = "knowledge-base/projects/atlas/knowledge/plan.md"
CWD = "/Users/alex/code/atlas-api"
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


def _page(vault: Path, rel: str, front: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}\n---\n# Page\n", encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    _page(v, ATLAS, "name: atlas\npriority: 🔴\nrepo: atlas-api")
    _page(v, NOTE, "name: plan")
    return v


def _row(blocks: list[dict[str, Any]], *, ts: str = TS, kind: str = "assistant") -> str:
    return json.dumps({"type": kind, "timestamp": ts, "cwd": CWD, "message": {"role": kind, "content": blocks}})


def _read(vault: Path, tid: str = "tu1", rel: str = NOTE) -> dict[str, Any]:
    return {"type": "tool_use", "id": tid, "name": "Read", "input": {"file_path": str(vault / rel)}}


def _edit(vault: Path, tid: str, rel: str) -> dict[str, Any]:
    return {"type": "tool_use", "id": tid, "name": "Write", "input": {"file_path": str(vault / rel)}}


def _text(t: str) -> dict[str, Any]:
    return {"type": "text", "text": t}


def _lines(path: Path, *rows: str, append: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a" if append else "w", encoding="utf-8") as f:
        f.write("".join(r + "\n" for r in rows))
    return path


def _src(path: Path, session: str = "s1", cwd: str = CWD, **kw: Any) -> SessionSource:
    return SessionSource(session, cwd, kw.pop("project_key", cwd), kw.pop("is_scout_run", False), None, path)


def _go(vault: Path, tmp_path: Path, srcs: list[SessionSource], state: Any = None) -> tuple[CollectResult, Any]:
    state = state or load_state(vault / ".scout-cache")
    res = collect(vault=vault, sessions=srcs, state=state, home=tmp_path / "home")
    save_state(vault / ".scout-cache", state)
    return res, state


def _t(tmp_path: Path, name: str = "s1") -> Path:
    return tmp_path / "claude" / "projects" / "-x" / f"{name}.jsonl"


def test_subagent_paths(tmp_path: Path) -> None:
    t = _t(tmp_path)
    assert subagent_paths(t) == []
    for n in ("b", "a"):
        _lines(t.parent / "s1" / "subagents" / f"agent-{n}.jsonl", "{}")
    assert [p.name for p in subagent_paths(t)] == ["agent-a.jsonl", "agent-b.jsonl"]


def test_collect_never_starts_a_subprocess(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The sessions index never runs git (tests/perf/test_sessions_index_perf.py): nor may the collector it calls.
    import subprocess

    def no_subprocess(*a: Any, **k: Any) -> None:
        raise AssertionError(f"collect started a subprocess: {a[:1]}")

    monkeypatch.setattr(subprocess, "Popen", no_subprocess)
    t = _lines(_t(tmp_path), _row([_text("Checking the plan."), _read(vault), _edit(vault, "tu2", NOTE)]))
    res, _state = _go(vault, tmp_path, [_src(t)])
    assert (res.rows, res.errors) == (4, 0)


def test_collect_writes_reads_and_work(vault: Path, tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), _row([_text("Checking the plan."), _read(vault), _edit(vault, "tu2", NOTE)]))
    res, state = _go(vault, tmp_path, [_src(t)])
    ledger = read_ledger(vault / ".scout-cache")
    assert [(r.page, r.reason, r.subagent) for r in ledger.reads] == [(NOTE, "Checking the plan.", False)]
    by_how = {w.how: w for w in ledger.works}
    assert by_how["wrote"].project == "atlas" and by_how["wrote"].detail == [NOTE]
    assert by_how["repo"].detail == ["atlas-api"] and by_how["repo"].at == TS
    assert ledger.kinds == {"s1": "owner:atlas-api"}
    assert state.sessions == {"s1": TS} and str(t) in state.marks
    assert (res.rows, res.errors, res.files_read) == (4, 0, 1)


def test_collect_twice_adds_nothing(vault: Path, tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    _, state = _go(vault, tmp_path, [_src(t)])
    second, _ = _go(vault, tmp_path, [_src(t)], state)
    assert (second.rows, second.files_read) == (0, 0)
    assert len(read_ledger(vault / ".scout-cache").reads) == 1


def test_resumed_session_adds_only_new_reads_and_keeps_first_at(vault: Path, tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    _, state = _go(vault, tmp_path, [_src(t)])
    _lines(t, _row([_read(vault, "tu9")], ts=TS2), append=True)
    second, _ = _go(vault, tmp_path, [_src(t)], state)
    ledger = read_ledger(vault / ".scout-cache")
    assert second.rows == 1 and [r.tool_use_id for r in ledger.reads] == ["tu1", "tu9"]
    assert [w.at for w in ledger.works if w.how == "repo"] == [TS]  # one repo link, written once


def test_excluded_session_writes_nothing(vault: Path, tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    res, state = _go(vault, tmp_path, [_src(t, cwd=str(tmp_path / "scratch"))])
    assert res.rows == 0 and not (vault / ".scout-cache" / LEDGER_NAME).exists()
    assert state.marks == {} and state.sessions == {}


def test_session_without_rows_is_not_recorded_but_is_marked(vault: Path, tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), _row([_text("nothing here")]))
    res, state = _go(vault, tmp_path, [_src(t, cwd="/Users/alex/code/other", project_key="/Users/alex/code/other")])
    assert res.rows == 0 and state.sessions == {} and str(t) in state.marks
    # The first read arrives later: first_at comes from the head of the file, not the appended range.
    _lines(t, _row([_read(vault)], ts=TS2), append=True)
    _go(vault, tmp_path, [_src(t, cwd="/Users/alex/code/other", project_key="/Users/alex/code/other")], state)
    assert state.sessions == {"s1": TS}


def test_first_at_falls_back_to_the_earliest_row(vault: Path, tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), json.dumps({"type": "user", "message": {"role": "user", "content": "x"}}))
    _lines(t, _row([_read(vault)], ts=TS2), append=True)
    _, state = _go(vault, tmp_path, [_src(t)])
    assert state.sessions == {"s1": TS2}


def test_unreadable_transcript_is_skipped(vault: Path, tmp_path: Path) -> None:
    res, state = _go(vault, tmp_path, [_src(_t(tmp_path))])
    assert res == CollectResult(0, 0, 0) and state.marks == {}


def test_no_timestamp_anywhere_records_nothing(vault: Path, tmp_path: Path) -> None:
    row = json.dumps({"type": "assistant", "message": {"content": [_read(vault)]}})
    t = _lines(_t(tmp_path), row)
    res, state = _go(vault, tmp_path, [_src(t)])
    assert res.rows == 0 and state.sessions == {}


def test_subagent_reads_attributed_to_parent(vault: Path, tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), _row([_text("Spawning.")]))
    sub = t.parent / "s1" / "subagents"
    _lines(sub / "agent-a.jsonl", _row([_read(vault, "sa1")]))
    (sub / "agent-a.meta.json").write_text(json.dumps({"description": "Survey the atlas plan"}), encoding="utf-8")
    _lines(sub / "agent-b.jsonl", json.dumps({"message": {"role": "user", "content": "Find the plan\nmore"}}))
    _lines(sub / "agent-b.jsonl", _row([_read(vault, "sb1", ATLAS)]), append=True)
    _lines(sub / "agent-c.jsonl", _row([_read(vault, "sc1", ATLAS)]))
    (sub / "agent-c.meta.json").write_text("not json", encoding="utf-8")
    _go(vault, tmp_path, [_src(t)])
    ledger = read_ledger(vault / ".scout-cache")
    assert {r.session for r in ledger.reads} == {"s1"} and all(r.subagent for r in ledger.reads)
    assert {r.tool_use_id: r.reason for r in ledger.reads} == {
        "sa1": "Survey the atlas plan",
        "sb1": "Find the plan",
        "sc1": None,
    }


def test_subagent_prompt_forms(tmp_path: Path) -> None:
    p = tmp_path / "agent-z.jsonl"
    assert collect_mod._subagent_reason(p) is None  # no file
    _lines(
        p,
        "garbage",
        json.dumps({"message": {"role": "assistant", "content": "no"}}),
        json.dumps({"message": {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": "Hi there"}]}}),
    )
    assert collect_mod._subagent_reason(p) == "Hi there"
    _lines(p, json.dumps({"message": {"role": "user", "content": [{"type": "image"}]}}))
    assert collect_mod._subagent_reason(p) is None
    _lines(p, *[json.dumps({"x": n}) for n in range(300)])
    assert collect_mod._subagent_reason(p) is None
    assert collect_mod._first_timestamp(p) is None
    assert collect_mod._first_timestamp(tmp_path / "gone.jsonl") is None
    assert collect_mod._transcript_cwd(p) is None
    assert collect_mod._transcript_cwd(tmp_path / "gone.jsonl") is None


def test_small_helpers_on_missing_or_odd_input(tmp_path: Path) -> None:
    gone = tmp_path / "gone.jsonl"
    mark = collect_mod.FileMark(1, 2, 3, 4, 5, "h", None)
    assert collect_mod._current(gone, mark) is False
    assert collect_mod._current(gone, None) is False
    short = _lines(tmp_path / "short.jsonl", json.dumps({"no": "stamp"}), "garbage")
    assert collect_mod._first_timestamp(short) is None
    assert collect_mod._prompt_text({"message": {"role": "user", "content": None}}) is None
    assert collect_mod._prompt_text(["not a row"]) is None


def test_backfill_skips_a_transcript_it_cannot_stat(vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "claude"
    (home / "projects" / "-x").mkdir(parents=True)
    os.symlink(tmp_path / "missing.jsonl", home / "projects" / "-x" / "dangling.jsonl")
    res = backfill(vault, home, since=NOW - timedelta(days=1), home=tmp_path / "home")
    assert res == CollectResult(0, 0, 0)


def test_append_failure_is_counted_and_retried(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    real = collect_mod.append_rows

    def boom(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(collect_mod, "append_rows", boom)
    res, state = _go(vault, tmp_path, [_src(t)])
    assert res.errors == 1 and res.rows == 0 and state.marks == {} and state.sessions == {}
    monkeypatch.setattr(collect_mod, "append_rows", real)
    again, _ = _go(vault, tmp_path, [_src(t)], state)
    assert again.rows > 0 and again.errors == 0


def _fail_on(monkeypatch: pytest.MonkeyPatch, *bad: Path) -> None:
    real = collect_mod.extract_file

    def flaky(path: Path, **kw: Any) -> Any:
        if path in bad:
            raise RuntimeError(f"cannot read {path}")
        return real(path, **kw)

    monkeypatch.setattr(collect_mod, "extract_file", flaky)


def test_one_failing_session_does_not_stop_the_others(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _lines(_t(tmp_path, "a"), _row([_read(vault, "ta")]))
    bad = _lines(_t(tmp_path, "bad"), _row([_read(vault, "tb")]))
    worse = _lines(_t(tmp_path, "worse"), _row([_read(vault, "tw")]))
    last = _lines(_t(tmp_path, "z"), _row([_read(vault, "tz")]))
    _fail_on(monkeypatch, bad, worse)
    srcs = [_src(first, "a"), _src(bad, "bad"), _src(worse, "worse"), _src(last, "z")]
    res, state = _go(vault, tmp_path, srcs)
    assert res.errors == 2 and {r.session for r in read_ledger(vault / ".scout-cache").reads} == {"a", "z"}
    assert set(state.marks) == {str(first), str(last)} and set(state.sessions) == {"a", "z"}
    # Where it broke, once per place, never the text: it can name a path.
    assert len(res.failures) == 1 and res.failures[0].startswith("RuntimeError at kb/usage/collect.py:")
    assert "cannot read" not in res.failures[0]
    # The sessions that worked are checkpointed: the next build adds nothing for them.
    again, _ = _go(vault, tmp_path, srcs, state)
    assert (again.rows, again.errors) == (0, 2)
    assert len(read_ledger(vault / ".scout-cache").reads) == 2


def test_broken_catalogue_still_records_reads(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any) -> None:
        raise RuntimeError("bad kb")

    monkeypatch.setattr(collect_mod, "catalogue", boom)
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    _go(vault, tmp_path, [_src(t)])
    ledger = read_ledger(vault / ".scout-cache")
    assert len(ledger.reads) == 1 and ledger.works == []


def test_unchanged_transcripts_cost_one_stat(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    _lines(t.parent / "s1" / "subagents" / "agent-a.jsonl", _row([_read(vault, "sa1")]))
    _, state = _go(vault, tmp_path, [_src(t)])
    opened: list[object] = []
    real_open = builtins.open
    real_path_open = Path.open

    def spy_open(f: Any, *a: Any, **k: Any) -> Any:
        opened.append(f)
        return real_open(f, *a, **k)

    def spy_path_open(self: Path, *a: Any, **k: Any) -> Any:
        opened.append(self)
        return real_path_open(self, *a, **k)

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(Path, "open", spy_path_open)
    import scout.changes.vault as changes_vault

    def no_vault_work(*_a: Any, **_k: Any) -> None:
        raise AssertionError("vault-wide work on a no-change collect")

    monkeypatch.setattr(collect_mod, "catalogue", no_vault_work)
    monkeypatch.setattr(changes_vault, "vault_roots", no_vault_work)
    monkeypatch.setattr(collect_mod, "context_links", no_vault_work)
    second = collect(vault=vault, sessions=[_src(t)], state=state, home=tmp_path / "home")
    assert second.rows == 0 and second.files_read == 0
    assert [o for o in opened if "jsonl" in str(o) and "claude" in str(o)] == []


def test_an_excluded_session_costs_no_vault_work_afterwards(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    ex = _lines(_t(tmp_path, "s2"), _row([_read(vault, "tx")]))
    srcs = [_src(t), _src(ex, "s2", cwd=str(tmp_path / "scratch"))]  # a temp dir: excluded
    _, state = _go(vault, tmp_path, srcs)
    assert load_state(vault / ".scout-cache").excluded == {str(ex)} and str(ex) not in state.marks
    opened: list[object] = []
    real_path_open = Path.open

    def spy_path_open(self: Path, *a: Any, **k: Any) -> Any:
        opened.append(self)
        return real_path_open(self, *a, **k)

    def no_vault_work(*_a: Any, **_k: Any) -> None:
        raise AssertionError("vault-wide work for an excluded session")

    import scout.changes.vault as changes_vault

    monkeypatch.setattr(Path, "open", spy_path_open)
    monkeypatch.setattr(collect_mod, "catalogue", no_vault_work)
    monkeypatch.setattr(changes_vault, "vault_roots", no_vault_work)
    monkeypatch.setattr(collect_mod, "context_links", no_vault_work)
    second = collect(vault=vault, sessions=srcs, state=load_state(vault / ".scout-cache"), home=tmp_path / "home")
    assert second == CollectResult(0, 0, 0)
    assert [o for o in opened if "jsonl" in str(o)] == []


def test_an_empty_origin_cwd_is_excluded(vault: Path, tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    res, state = _go(vault, tmp_path, [_src(t, cwd="", project_key="")])
    assert res.rows == 0 and not (vault / ".scout-cache" / LEDGER_NAME).exists()
    assert state.excluded == {str(t)} and state.marks == {}


def test_the_state_keeps_only_the_reason_line_of_the_last_text(vault: Path, tmp_path: Path) -> None:
    long = "  First   line of a long answer " + "x" * 400 + "\nsecond line\n" + "y" * 5000
    t = _lines(_t(tmp_path), _row([_read(vault), _text(long)]))
    blank = _lines(_t(tmp_path, "s2"), _row([_text("   \n  ")]))
    _go(vault, tmp_path, [_src(t), _src(blank, "s2")])
    marks = load_state(vault / ".scout-cache").marks
    kept = marks[str(t)].last_text
    assert kept == reason_line(long) and kept is not None and len(kept) <= 200
    assert marks[str(blank)].last_text is None


def test_a_saving_build_prunes_gone_files_and_old_sessions(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    cache = vault / ".scout-cache"
    gone = str(tmp_path / "gone.jsonl")
    stale = _lines(_t(tmp_path, "stale"), "{}")
    os.utime(stale, (1_500_000_000, 1_500_000_000))  # untouched for more than a year
    mark = FileMark(1, 2, 3, 4, 5, "h", None)
    state = UsageState(
        {gone: mark, str(stale): mark},
        {"ancient": "2025-01-01T00:00:00Z", "recent": TS},
        "2026-11-24T11:00:00Z",
        None,
        {gone},
    )
    save_state(cache, state)
    # Nothing changes and no compaction is due: the state file is left as it was.
    update_from_index(_opts(vault), [], BuildStats(), transcripts={})
    assert load_state(cache) == state
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    update_from_index(_opts(vault), [_sess()], BuildStats(), transcripts={"d1": t})
    after = load_state(cache)
    assert set(after.marks) == {str(t)}
    assert set(after.sessions) == {"recent", "s1"}
    assert after.excluded == set()


def test_prune_keeps_what_this_build_looked_up(tmp_path: Path) -> None:
    t = _lines(_t(tmp_path), "{}")
    sub = _lines(t.parent / "s1" / "subagents" / "agent-a.jsonl", "{}")
    for p in (t, sub):
        os.utime(p, (1_500_000_000, 1_500_000_000))
    mark = FileMark(1, 2, 3, 4, 5, "h", None)
    old = "2025-01-01T00:00:00Z"
    state = UsageState({str(t): mark, str(sub): mark}, {"s1": old, "bad": "garbage"}, None, None, {str(t)})
    collect_mod._prune(state, NOW, [_src(t)])
    assert set(state.marks) == {str(t), str(sub)}
    assert state.sessions == {"s1": old} and state.excluded == {str(t)}


def test_collect_reads_only_project_front_pages(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb.usage import catalogue as catalogue_mod

    _page(vault, "knowledge-base/people/sam.md", "name: Sam\nimportant: true")
    seen: list[Path] = []
    real = catalogue_mod._front_matter
    monkeypatch.setattr(catalogue_mod, "_front_matter", lambda p: seen.append(p) or real(p))
    cat, projects_dir = collect_mod._catalogue(vault)
    assert set(cat.projects) == {"atlas"} and projects_dir == "knowledge-base/projects"
    assert [p.relative_to(vault.resolve()).as_posix() for p in seen] == [ATLAS]


def test_backfill_covers_old_transcripts_once(vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "claude"
    old = _lines(_t(tmp_path, "old"), _row([_read(vault)]))
    os.utime(old, (1_700_000_000, 1_700_000_000))
    ancient = _lines(_t(tmp_path, "ancient"), _row([_read(vault, "tz")]))
    os.utime(ancient, (1_500_000_000, 1_500_000_000))
    _lines(_t(tmp_path, "nocwd"), json.dumps({"type": "user"}), "garbage")
    since = datetime.fromtimestamp(1_600_000_000, tz=UTC)
    first = backfill(vault, home, since=since, home=tmp_path / "home")
    assert first.rows > 0 and first.errors == 0
    ledger = read_ledger(vault / ".scout-cache")
    assert {r.session for r in ledger.reads} == {"old"} and ledger.kinds == {"old": "owner:atlas-api"}
    assert backfill(vault, home, since=since, home=tmp_path / "home").rows == 0
    assert not (vault / ".scout-cache" / "sessions-transcripts.cache.json").exists()


def test_backfill_counts_a_state_save_failure(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collect_mod, "save_state", lambda *_a: False)
    res = backfill(vault, tmp_path / "claude", since=NOW - timedelta(days=1), home=tmp_path / "home")
    assert res.errors == 1


def _opts(vault: Path, now: datetime = NOW) -> Any:
    return SimpleNamespace(data_dir=vault, now=now)


def _sess(sid: str = "d1", cli: str | None = "s1") -> Any:
    return SimpleNamespace(id=sid, cli_session_id=cli, origin_cwd=CWD, project_key=CWD, is_scout_run=False, title=None)


def test_update_from_index_collects_looked_up_sessions_and_compacts(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    other = _lines(_t(tmp_path, "s2"), _row([_read(vault, "tx")]))
    stats = BuildStats()
    update_from_index(_opts(vault), [_sess(), _sess("d2", "s2")], stats, transcripts={"d1": t})
    cache = vault / ".scout-cache"
    assert stats.kb_usage_rows > 0 and stats.kb_usage_errors == 0
    assert {r.session for r in read_ledger(cache).reads} == {"s1"} and str(other) not in load_state(cache).marks
    state = load_state(cache)
    assert state.compacted_at == "2026-11-24T12:00:00Z"
    # Fresh compaction stamp, small ledger: no compaction on the next build.
    stamp = state.compacted_at
    update_from_index(_opts(vault, NOW + timedelta(days=1)), [_sess()], BuildStats(), transcripts={"d1": t})
    assert load_state(cache).compacted_at == stamp
    update_from_index(_opts(vault, NOW + timedelta(days=8)), [_sess()], BuildStats(), transcripts={"d1": t})
    assert load_state(cache).compacted_at != stamp


def test_update_from_index_saves_state_only_when_it_changed(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    other = "/Users/alex/code/other"
    t = _lines(_t(tmp_path), _row([_text("nothing to record")]))
    sess = _sess()
    sess.origin_cwd = sess.project_key = other
    saves: list[int] = []
    real = collect_mod.save_state
    monkeypatch.setattr(collect_mod, "save_state", lambda *a: saves.append(1) or real(*a))
    # A first read yields no rows but advances the mark (and stamps the compaction): saved.
    update_from_index(_opts(vault), [sess], BuildStats(), transcripts={"d1": t})
    assert saves and str(t) in load_state(vault / ".scout-cache").marks
    # Nothing changed and no compaction is due: no save.
    saves.clear()
    update_from_index(_opts(vault), [sess], BuildStats(), transcripts={"d1": t})
    assert saves == []
    # The mark moves again with zero rows: saved.
    _lines(t, _row([_text("still nothing")], ts=TS2), append=True)
    update_from_index(_opts(vault), [sess], BuildStats(), transcripts={"d1": t})
    assert len(saves) == 1


def test_update_from_index_compacts_an_oversize_ledger(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(collect_mod, "COMPACT_BYTES", 10)
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    cache = vault / ".scout-cache"
    state = load_state(cache)
    state.compacted_at = "2026-11-24T11:00:00Z"
    save_state(cache, state)
    update_from_index(_opts(vault), [_sess()], BuildStats(), transcripts={"d1": t})
    assert load_state(cache).compacted_at == "2026-11-24T12:00:00Z"


def test_an_oversize_ledger_with_nothing_to_drop_is_compacted_once(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(collect_mod, "COMPACT_BYTES", 10)
    runs: list[int] = []
    real = collect_mod.compact
    monkeypatch.setattr(collect_mod, "compact", lambda cache, **kw: runs.append(1) or real(cache, **kw))
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    cache = vault / ".scout-cache"
    state = load_state(cache)
    state.compacted_at = "2026-11-24T11:00:00Z"
    save_state(cache, state)
    update_from_index(_opts(vault), [_sess()], BuildStats(), transcripts={"d1": t})
    update_from_index(_opts(vault), [_sess()], BuildStats(), transcripts={"d1": t})
    assert len(runs) == 1
    assert load_state(cache).compacted_size == (cache / LEDGER_NAME).stat().st_size
    # More than twice the size it had after that compaction: due again.
    _lines(t, _row([_read(vault, f"tu{i}") for i in range(2, 12)], ts=TS2), append=True)
    update_from_index(_opts(vault), [_sess()], BuildStats(), transcripts={"d1": t})
    assert len(runs) == 2


def test_a_compaction_skipped_for_the_lock_is_tried_next_build(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    real = collect_mod.compact
    monkeypatch.setattr(collect_mod, "compact", lambda *_a, **_k: None)  # another process holds the lock
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    cache = vault / ".scout-cache"
    update_from_index(_opts(vault), [_sess()], BuildStats(), transcripts={"d1": t})
    assert load_state(cache).compacted_at is None
    monkeypatch.setattr(collect_mod, "compact", real)
    update_from_index(_opts(vault), [_sess()], BuildStats(), transcripts={"d1": t})
    assert load_state(cache).compacted_at == "2026-11-24T12:00:00Z"


def test_compaction_due_by_age_or_by_growth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = load_state(tmp_path)
    state.compacted_at = "2026-11-24T11:00:00Z"
    assert collect_mod._compaction_due(tmp_path, state, NOW) is False  # fresh stamp, no ledger
    assert collect_mod._compaction_due(tmp_path, state, NOW + timedelta(days=8)) is True
    (tmp_path / LEDGER_NAME).write_bytes(b"x" * 100)
    monkeypatch.setattr(collect_mod, "COMPACT_BYTES", 10)
    for size, due in ((60, False), (40, True), (None, True)):
        state.compacted_size = size
        assert collect_mod._compaction_due(tmp_path, state, NOW) is due, size
    monkeypatch.setattr(collect_mod, "COMPACT_BYTES", 1000)
    assert collect_mod._compaction_due(tmp_path, state, NOW) is False


def test_update_from_index_counts_state_save_failures(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(collect_mod, "save_state", lambda *_a: False)
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    stats = BuildStats()
    update_from_index(_opts(vault), [_sess()], stats, transcripts={"d1": t})
    assert stats.kb_usage_errors == 2  # the checkpoint save, then the post-compaction save
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "kb usage" in err


def test_update_from_index_checkpoints_past_a_failing_session(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    good = _lines(_t(tmp_path), _row([_read(vault)]))
    bad = _lines(_t(tmp_path, "s2"), _row([_read(vault, "tb")]))
    _fail_on(monkeypatch, bad)
    cache = vault / ".scout-cache"
    sessions, transcripts = [_sess(), _sess("d2", "s2")], {"d1": good, "d2": bad}
    stats = BuildStats()
    update_from_index(_opts(vault), sessions, stats, transcripts=transcripts)
    assert stats.kb_usage_errors == 1 and stats.kb_usage_rows > 0
    assert set(load_state(cache).marks) == {str(good)}
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "1 error while recording KB reads" in err
    assert "RuntimeError at kb/usage/collect.py:" in err and "cannot read" not in err
    # The regression (#918): every later build appended the good session's rows again.
    size = (cache / LEDGER_NAME).stat().st_size
    again = BuildStats()
    update_from_index(_opts(vault), sessions, again, transcripts=transcripts)
    assert again.kb_usage_rows == 0 and (cache / LEDGER_NAME).stat().st_size == size


def test_a_shell_token_that_is_no_home_does_not_break_the_build(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What broke a live install: ``kb read … | head -n ~5``. ``~5`` is no user's home, so
    # ``Path.expanduser`` raised RuntimeError and the build ended before it saved its checkpoint.
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    bash = {
        "type": "tool_use",
        "id": "tb",
        "name": "Bash",
        "input": {"command": f"scoutctl kb read {NOTE} --repo {vault} | head -n ~5"},
    }
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    other = _lines(_t(tmp_path, "s2"), _row([bash]))
    cache = vault / ".scout-cache"
    sessions, transcripts = [_sess(), _sess("d2", "s2")], {"d1": t, "d2": other}
    stats = BuildStats()
    update_from_index(_opts(vault), sessions, stats, transcripts=transcripts)
    assert stats.kb_usage_errors == 0
    assert {(r.session, r.tool_use_id) for r in read_ledger(cache).reads} == {("s1", "tu1"), ("s2", "tb")}
    assert set(load_state(cache).marks) == {str(t), str(other)}
    again = BuildStats()
    update_from_index(_opts(vault), sessions, again, transcripts=transcripts)
    assert again.kb_usage_rows == 0


def test_a_ledger_bloated_by_repeat_appends_heals_on_the_next_build(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An install hit by #918 has the same rows many times over and no state file.
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    cache = vault / ".scout-cache"
    for _ in range(50):
        collect(vault=vault, sessions=[_src(t)], state=UsageState({}, {}, None), home=tmp_path / "home")
    rows = (cache / LEDGER_NAME).read_text(encoding="utf-8").splitlines()
    assert len(rows) == 150 and len(set(rows)) == 3 and not (cache / "kb-usage.state.json").exists()
    update_from_index(_opts(vault), [_sess()], BuildStats(), transcripts={"d1": t})
    rows = (cache / LEDGER_NAME).read_text(encoding="utf-8").splitlines()
    assert len(rows) == 3 and str(t) in load_state(cache).marks


def test_update_from_index_uses_the_desktop_id_without_a_cli_id(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    t = _lines(_t(tmp_path), _row([_read(vault)]))
    update_from_index(_opts(vault), [_sess("d1", None)], BuildStats(), transcripts={"d1": t})
    assert set(read_ledger(vault / ".scout-cache").kinds) == {"d1"}


def test_compaction_due_with_an_unparseable_stamp(tmp_path: Path) -> None:
    state = load_state(tmp_path)
    state.compacted_at = "garbage"
    assert collect_mod._compaction_due(tmp_path, state, NOW) is True
